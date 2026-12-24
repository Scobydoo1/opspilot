"""Alertmanager webhook receiver: POST /alerts (v4 JSON), GET /health.

Alerts go into a bounded queue handled by a single worker, so approvals are
asked one at a time. Notifications with the same groupKey within 10 minutes
are dropped (Alertmanager re-sends firing groups every repeat_interval).

When OPSPILOT_WEBHOOK_TOKEN is set, every POST must carry
`Authorization: Bearer <token>` (401 otherwise, answered before the body is
read). Listening without a token is refused, on loopback too: Docker Desktop
forwards host.docker.internal to the host's loopback, so every container can reach it.
Only `Content-Type: application/json` without an `Origin` header is accepted,
so a web page in the engineer's browser cannot post alerts to a loopback
listener. Bodies are size-checked, slow clients time out, at most 16
connections are handled at once, a full queue answers 429, labels and
annotations must be maps of strings, and `serve` runs at most
OPSPILOT_MAX_DIAGNOSES_PER_HOUR diagnoses (default 20) in any hour.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mcp_server.system import system

MAX_BODY = 256_000          # Alertmanager payloads are a few KB
MAX_HANDLERS = 16
MAX_DIAGNOSES_PER_HOUR = 20
MAX_QUEUE = 20
REQUEST_TIMEOUT_S = 10
DEDUPE_S = 600
TOKEN_ENV = "OPSPILOT_WEBHOOK_TOKEN"
TOKEN_HINT = (f"set {TOKEN_ENV} in .env (generate one with: "
              "python -c \"import secrets; print(secrets.token_urlsafe(32))\") and give Alertmanager the same value "
              "(make observability puts it in the Secret opspilot-webhook-token)")


class WebhookConfigError(ValueError):
    pass


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def bind_problem(host: str, token: str | None) -> str | None:
    """Why the receiver must not listen on `host` with this token, or None. A token is
    needed everywhere: loopback is not private under Docker Desktop, which forwards
    host.docker.internal from every container to the host's 127.0.0.1."""
    if token:
        return None
    where = "loopback" if is_loopback(host) else (host or "all interfaces")
    return (f"refusing to listen on {where} without a token: anyone who can reach the port could start diagnoses "
            f"(under Docker Desktop every container reaches the host's loopback through host.docker.internal). "
            f"{TOKEN_HINT[0].upper()}{TOKEN_HINT[1:]}.")


def _string_map(value) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())


def payload_problem(payload) -> str | None:
    """Why an Alertmanager payload is malformed, or None. Labels and annotations
    must be maps of strings: they are formatted into the model's input."""
    if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
        return "payload must be an object with an 'alerts' list"
    for field in ("commonLabels", "commonAnnotations", "groupLabels"):
        if payload.get(field) is not None and not _string_map(payload[field]):
            return f"{field} must be a map of strings"
    for i, alert in enumerate(payload["alerts"]):
        if not isinstance(alert, dict):
            return f"alerts[{i}] must be an object"
        for field in ("labels", "annotations"):
            if alert.get(field) is not None and not _string_map(alert[field]):
                return f"alerts[{i}].{field} must be a map of strings"
    return None


class DiagnosisLimiter:
    """At most max_per_hour diagnoses in any sliding hour: each one is a paid LLM run and
    possibly an approval prompt, and a forged alert per minute must not become either."""

    def __init__(self, max_per_hour: int = MAX_DIAGNOSES_PER_HOUR, clock=time.monotonic):
        self.max_per_hour = max_per_hour
        self.clock = clock
        self._times: list[float] = []

    def allow(self) -> bool:
        now = self.clock()
        self._times = [t for t in self._times if now - t < 3600]
        if len(self._times) >= self.max_per_hour:
            return False
        self._times.append(now)
        return True


def limiter_from_env(environ=None) -> DiagnosisLimiter:
    environ = os.environ if environ is None else environ
    try:
        n = int(environ.get("OPSPILOT_MAX_DIAGNOSES_PER_HOUR", MAX_DIAGNOSES_PER_HOUR))
    except ValueError:
        n = MAX_DIAGNOSES_PER_HOUR
    return DiagnosisLimiter(max(1, n))


class AlertQueue:
    def __init__(self, dedupe_s: float = DEDUPE_S, clock=time.monotonic, maxsize: int = MAX_QUEUE):
        self.dedupe_s = dedupe_s
        self.clock = clock
        self._q: queue.Queue = queue.Queue(maxsize=maxsize)
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def offer(self, payload) -> str:
        """Returns 'queued', 'duplicate', 'ignored', 'invalid' or 'full'."""
        if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
            return "ignored"
        if payload_problem(payload):
            return "invalid"
        if payload.get("status") != "firing":
            return "ignored"
        namespace = (payload.get("commonLabels") or {}).get("namespace")
        if namespace not in (None, system().namespace):
            return "ignored"
        key = str(payload.get("groupKey") or json.dumps(sorted(
            json.dumps(a.get("labels") or {}, sort_keys=True) for a in payload["alerts"])))
        now = self.clock()
        with self._lock:
            self._seen = {k: t for k, t in self._seen.items() if now - t < self.dedupe_s}
            if key in self._seen:
                return "duplicate"
            try:
                self._q.put_nowait(payload)
            except queue.Full:  # not recorded as seen: Alertmanager's retry can get in later
                return "full"
            self._seen[key] = now
        return "queued"

    def get(self, timeout: float | None = None):
        return self._q.get(timeout=timeout)

    def size(self) -> int:
        return self._q.qsize()


def make_handler(alert_queue: AlertQueue, token: str | None = None, timeout: float = REQUEST_TIMEOUT_S):
    expected = token.encode() if token else None

    class Handler(BaseHTTPRequestHandler):
        server_version = "opspilot-agent"

        def _send(self, code: int, body: dict, headers: dict | None = None) -> None:
            data = json.dumps(body).encode()
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)
            except OSError:  # the client went away; nothing to answer
                self.close_connection = True

        def _authorized(self) -> bool:
            if expected is None:
                return True
            scheme, _, value = (self.headers.get("Authorization") or "").strip().partition(" ")
            return scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), expected)

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                self._send(200, {"status": "ok", "queued": alert_queue.size()})
            else:
                self._send(404, {"error": "not found"})

        def _drain(self, length: int) -> None:
            """Read what has already arrived of a refused request's body (at most 64 KB, at
            most about a second), so the client gets a clean answer rather than a reset."""
            deadline = time.monotonic() + 1.0
            remaining = min(length, 65_536)
            try:
                self.connection.settimeout(0.2)
                while remaining > 0 and time.monotonic() < deadline:
                    chunk = self.rfile.read1(remaining)
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass

        def _refuse(self, code: int, error: str, length: int = 0, headers: dict | None = None) -> None:
            self.close_connection = True
            if length > 0:
                self._drain(length)
            self._send(code, {"error": error}, {"Connection": "close", **(headers or {})})

        def do_POST(self):  # noqa: N802
            if self.path != "/alerts":
                return self._send(404, {"error": "not found"})
            if self.headers.get("Origin") is not None:  # browsers send it; Alertmanager does not
                return self._refuse(403, "requests from web pages are not accepted")
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                return self._refuse(415, "Content-Type must be application/json")
            raw = self.headers.get("Content-Length")
            try:
                length = int(raw)
            except (TypeError, ValueError):
                return self._send(400, {"error": "Content-Length must be an integer"})
            if length > MAX_BODY:
                return self._send(413, {"error": f"body larger than {MAX_BODY} bytes"})
            if length <= 0:
                return self._send(400, {"error": "empty or negative Content-Length"})
            if not self._authorized():  # before reading the body: no buffering for strangers
                return self._refuse(401, "missing or wrong bearer token", length, {"WWW-Authenticate": "Bearer"})
            try:
                body = self.rfile.read(length)
            except TimeoutError:
                return self._send(408, {"error": "request body not received in time"})
            if len(body) < length:
                return self._send(400, {"error": "body shorter than Content-Length"})
            try:
                payload = json.loads(body)
            except ValueError:
                return self._send(400, {"error": "invalid JSON"})
            problem = payload_problem(payload)
            if problem:
                return self._send(400, {"error": problem})
            result = alert_queue.offer(payload)
            if result == "full":
                return self._send(429, {"error": "too many alerts queued; retry later"}, {"Retry-After": "60"})
            self._send(202, {"result": result})

        def log_message(self, fmt, *args):  # keep stdout for the approval prompts
            pass

    Handler.timeout = timeout  # socket timeout for each request: a slow client cannot hold a thread
    return Handler


class BoundedHTTPServer(ThreadingHTTPServer):
    """A thread per connection, but at most max_handlers at once: connections beyond
    that are closed straight away instead of each getting a thread and a buffer."""

    daemon_threads = True

    def __init__(self, address, handler, max_handlers: int = MAX_HANDLERS):
        self.max_handlers = max_handlers
        self._slots = threading.BoundedSemaphore(max_handlers)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def start_server(port: int, alert_queue: AlertQueue, host: str = "127.0.0.1", token: str | None = None,
                 timeout: float = REQUEST_TIMEOUT_S, poll_interval: float = 0.5, max_handlers: int = MAX_HANDLERS):
    server = BoundedHTTPServer((host, port), make_handler(alert_queue, token=token, timeout=timeout),
                               max_handlers=max_handlers)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": poll_interval}, name="webhook",
                              daemon=True)
    thread.start()
    return server, thread


def serve(port: int, handle, host: str = "127.0.0.1", token: str | None = None, print_fn=print,
          limiter: DiagnosisLimiter | None = None) -> None:
    """Run forever: receive alerts and call handle(payload) for each, one at a time,
    at most limiter.max_per_hour in any hour."""
    limiter = limiter or limiter_from_env()
    problem = bind_problem(host, token)
    if problem:
        raise WebhookConfigError(problem)
    alert_queue = AlertQueue()
    server, _ = start_server(port, alert_queue, host, token=token)
    print_fn(f"[opspilot] webhook listening on http://{host}:{port}/alerts, bearer token required (Ctrl+C to stop)")
    try:
        while True:
            payload = alert_queue.get()
            if not limiter.allow():
                print_fn(f"[opspilot] skipping an alert: {limiter.max_per_hour} diagnoses in the last hour "
                         "(OPSPILOT_MAX_DIAGNOSES_PER_HOUR)")
                continue
            try:
                handle(payload)
            except Exception as exc:  # keep serving; the session log has the details
                print_fn(f"[opspilot] error while handling alert: {type(exc).__name__}: {exc}")
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
