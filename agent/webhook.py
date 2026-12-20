"""Alertmanager webhook receiver: POST /alerts (v4 JSON), GET /health.

Alerts go into a queue handled by a single worker, so approvals are asked one
at a time. Notifications with the same groupKey within 10 minutes are dropped
(Alertmanager re-sends firing groups every repeat_interval).
"""

from __future__ import annotations

import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 1_000_000
DEDUPE_S = 600
NAMESPACE = "opspilot"


class AlertQueue:
    def __init__(self, dedupe_s: float = DEDUPE_S, clock=time.monotonic):
        self.dedupe_s = dedupe_s
        self.clock = clock
        self._q: queue.Queue = queue.Queue()
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def offer(self, payload) -> str:
        """Returns 'queued', 'duplicate' or 'ignored'."""
        if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
            return "ignored"
        if payload.get("status") != "firing":
            return "ignored"
        namespace = (payload.get("commonLabels") or {}).get("namespace")
        if namespace not in (None, NAMESPACE):
            return "ignored"
        key = str(payload.get("groupKey") or json.dumps(sorted(
            json.dumps(a.get("labels", {}), sort_keys=True) for a in payload["alerts"])))
        now = self.clock()
        with self._lock:
            self._seen = {k: t for k, t in self._seen.items() if now - t < self.dedupe_s}
            if key in self._seen:
                return "duplicate"
            self._seen[key] = now
        self._q.put(payload)
        return "queued"

    def get(self, timeout: float | None = None):
        return self._q.get(timeout=timeout)

    def size(self) -> int:
        return self._q.qsize()


def make_handler(alert_queue: AlertQueue):
    class Handler(BaseHTTPRequestHandler):
        server_version = "opspilot-agent"

        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                self._send(200, {"status": "ok", "queued": alert_queue.size()})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if self.path != "/alerts":
                return self._send(404, {"error": "not found"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return self._send(413 if length > MAX_BODY else 400, {"error": "bad body size"})
            try:
                payload = json.loads(self.rfile.read(length))
            except ValueError:
                return self._send(400, {"error": "invalid JSON"})
            self._send(202, {"result": alert_queue.offer(payload)})

        def log_message(self, fmt, *args):  # keep stdout for the approval prompts
            pass

    return Handler


def start_server(port: int, alert_queue: AlertQueue, host: str = "0.0.0.0"):
    server = ThreadingHTTPServer((host, port), make_handler(alert_queue))
    thread = threading.Thread(target=server.serve_forever, name="webhook", daemon=True)
    thread.start()
    return server, thread


def serve(port: int, handle, host: str = "0.0.0.0", print_fn=print) -> None:
    """Run forever: receive alerts and call handle(payload) for each, one at a time."""
    alert_queue = AlertQueue()
    server, _ = start_server(port, alert_queue, host)
    print_fn(f"[opspilot] webhook listening on http://{host}:{port}/alerts (Ctrl+C to stop)")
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
