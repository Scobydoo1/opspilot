"""Alertmanager webhook receiver: POST /alerts (v4 JSON), GET /health.

Alerts go into a bounded queue handled by a single worker, so approvals are
asked one at a time. Notifications with the same groupKey within 10 minutes
are dropped (Alertmanager re-sends firing groups every repeat_interval).

When OPSPILOT_WEBHOOK_TOKEN is set, every POST must carry
`Authorization: Bearer <token>` (401 otherwise). Binding to anything but a
loopback address without a token is refused. Bodies are size-checked, slow
clients time out, a full queue answers 429, and labels and annotations must
be maps of strings.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 1_000_000
MAX_QUEUE = 20
REQUEST_TIMEOUT_S = 10
DEDUPE_S = 600
NAMESPACE = "opspilot"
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
    """Why the receiver must not listen on `host` with this token, or None."""
    if token or is_loopback(host):
        return None
    return (f"refusing to listen on {host or 'all interfaces'!s} without a token: anyone who can reach the port "
            f"could start diagnoses. Either listen on 127.0.0.1, or {TOKEN_HINT}.")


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
        if namespace not in (None, NAMESPACE):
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

        def do_POST(self):  # noqa: N802
            if self.path != "/alerts":
                return self._send(404, {"error": "not found"})
            raw = self.headers.get("Content-Length")
            try:
                length = int(raw)
            except (TypeError, ValueError):
                return self._send(400, {"error": "Content-Length must be an integer"})
            if length > MAX_BODY:
                return self._send(413, {"error": f"body larger than {MAX_BODY} bytes"})
            if length <= 0:
                return self._send(400, {"error": "empty or negative Content-Length"})
            try:  # read the (bounded) body before answering, so even a 401 reaches the client cleanly
                body = self.rfile.read(length)
            except TimeoutError:
                return self._send(408, {"error": "request body not received in time"})
            if len(body) < length:
                return self._send(400, {"error": "body shorter than Content-Length"})
            if not self._authorized():
                return self._send(401, {"error": "missing or wrong bearer token"}, {"WWW-Authenticate": "Bearer"})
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


def start_server(port: int, alert_queue: AlertQueue, host: str = "127.0.0.1", token: str | None = None,
                 timeout: float = REQUEST_TIMEOUT_S, poll_interval: float = 0.5):
    server = ThreadingHTTPServer((host, port), make_handler(alert_queue, token=token, timeout=timeout))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": poll_interval}, name="webhook",
                              daemon=True)
    thread.start()
    return server, thread


def serve(port: int, handle, host: str = "127.0.0.1", token: str | None = None, print_fn=print) -> None:
    """Run forever: receive alerts and call handle(payload) for each, one at a time."""
    problem = bind_problem(host, token)
    if problem:
        raise WebhookConfigError(problem)
    alert_queue = AlertQueue()
    server, _ = start_server(port, alert_queue, host, token=token)
    auth = "bearer token required" if token else "no token (loopback only)"
    print_fn(f"[opspilot] webhook listening on http://{host}:{port}/alerts, {auth} (Ctrl+C to stop)")
    try:
        while True:
            payload = alert_queue.get()
            try:
                handle(payload)
            except Exception as exc:  # keep serving; the session log has the details
                print_fn(f"[opspilot] error while handling alert: {type(exc).__name__}: {exc}")
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
