import json
import urllib.request

from agent.webhook import AlertQueue, start_server

PAYLOAD = {"version": "4", "groupKey": "{}:{alertname=\"HighErrorRate\"}", "status": "firing",
           "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "service": "orders"}}]}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_dedupe_by_group_key():
    clock = Clock()
    q = AlertQueue(dedupe_s=600, clock=clock)
    assert q.offer(PAYLOAD) == "queued"
    assert q.offer(PAYLOAD) == "duplicate"
    clock.t += 601
    assert q.offer(PAYLOAD) == "queued"
    assert q.size() == 2


def test_resolved_and_malformed_ignored():
    q = AlertQueue()
    assert q.offer({**PAYLOAD, "status": "resolved"}) == "ignored"
    assert q.offer({"nope": 1}) == "ignored"
    assert q.size() == 0


def test_other_namespace_ignored():
    q = AlertQueue()
    other = {**PAYLOAD, "groupKey": "x", "commonLabels": {"namespace": "kube-system"}}
    assert q.offer(other) == "ignored"


def test_http_post_queues_alert():
    q = AlertQueue()
    server, thread = start_server(0, q, host="127.0.0.1")
    try:
        port = server.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/alerts", data=json.dumps(PAYLOAD).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 202 and json.loads(resp.read())["result"] == "queued"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
            assert resp.status == 200
        assert q.get(timeout=1)["groupKey"] == PAYLOAD["groupKey"]
        bad = urllib.request.Request(f"http://127.0.0.1:{port}/alerts", data=b"{not json", method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(bad, timeout=5)
            raise AssertionError("expected 400")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        server.shutdown()


# ------------------------------------------------------------------ hardening (S2, L8)
import socket  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

from agent import webhook  # noqa: E402

TOKEN = "t0ken-for-tests-0123456789abcdef"


@pytest.fixture
def server():
    """start(token=None, maxsize=20, timeout=10) -> (queue, port); every server is shut down after the test."""
    started = []

    def start(token=None, maxsize=20, timeout=10.0):
        q = AlertQueue(maxsize=maxsize)
        srv, _ = start_server(0, q, host="127.0.0.1", token=token, timeout=timeout, poll_interval=0.02)
        started.append(srv)
        return q, srv.server_address[1]

    yield start
    for srv in started:
        srv.shutdown()


def post(port, payload, headers=None):
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/alerts", data=data, method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def raw(port, data: bytes, timeout=5.0) -> bytes:
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        s.sendall(data)
        return s.recv(200).split(b"\r\n", 1)[0]
    finally:
        s.close()


@pytest.mark.parametrize("headers,code", [
    ({}, 401),
    ({"Authorization": "Bearer wrong-token"}, 401),
    ({"Authorization": TOKEN}, 401),                      # no scheme
    ({"Authorization": f"Basic {TOKEN}"}, 401),
    ({"Authorization": f"Bearer {TOKEN}"}, 202),
    ({"Authorization": f"bearer {TOKEN}"}, 202),          # the scheme is case-insensitive
])
def test_post_needs_the_bearer_token_when_one_is_set(server, headers, code):
    q, port = server(token=TOKEN)
    status, _ = post(port, PAYLOAD, headers)
    assert status == code
    assert q.size() == (1 if code == 202 else 0)


def test_token_is_compared_in_constant_time(server, monkeypatch):
    calls = []
    real = webhook.hmac.compare_digest
    monkeypatch.setattr(webhook.hmac, "compare_digest", lambda a, b: calls.append((a, b)) or real(a, b))
    _, port = server(token=TOKEN)
    post(port, PAYLOAD, {"Authorization": "Bearer nope"})
    assert calls and calls[0][1] == TOKEN.encode()


def test_no_token_on_loopback_accepts_posts(server):
    q, port = server(token=None)
    assert post(port, PAYLOAD)[0] == 202 and q.size() == 1


def test_queue_is_capped_and_says_429(server):
    q, port = server(maxsize=2)
    for i in range(2):
        assert post(port, {**PAYLOAD, "groupKey": f"k{i}"}) == (202, {"result": "queued"})
    assert post(port, {**PAYLOAD, "groupKey": "k2"})[0] == 429
    q.get(timeout=1)  # a slot frees up: the refused group was not recorded as seen
    assert post(port, {**PAYLOAD, "groupKey": "k2"}) == (202, {"result": "queued"})


def test_alert_queue_full_is_not_a_duplicate():
    q = AlertQueue(maxsize=1)
    assert q.offer({**PAYLOAD, "groupKey": "a"}) == "queued"
    assert q.offer({**PAYLOAD, "groupKey": "b"}) == "full"
    q.get(timeout=1)
    assert q.offer({**PAYLOAD, "groupKey": "b"}) == "queued"


@pytest.mark.parametrize("length,code", [
    (None, b"400"), ("abc", b"400"), ("-5", b"400"), ("0", b"400"), (str(webhook.MAX_BODY + 1), b"413"),
])
def test_content_length_guard(server, length, code):
    _, port = server()
    head = b"POST /alerts HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n" + (b"" if length is None else f"Content-Length: {length}\r\n".encode())
    assert code in raw(port, head + b"\r\n")


def test_handler_times_out_a_slow_body(server):
    assert webhook.REQUEST_TIMEOUT_S == 10
    _, port = server(timeout=0.5)
    t0 = time.monotonic()
    line = raw(port, b"POST /alerts HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                     b"Content-Length: 100\r\n\r\n{", timeout=5)
    assert time.monotonic() - t0 < 4 and (line == b"" or b"408" in line)


@pytest.mark.parametrize("alert", [
    {"labels": ["not", "a", "dict"]},                                     # probe3: crashed alert_message
    {"labels": {"alertname": "A", "count": 3}},
    {"labels": {"alertname": "A"}, "annotations": "text"},
    {"labels": {"alertname": "A"}, "annotations": {"description": ["x"]}},
    "not-an-object",
])
def test_labels_and_annotations_must_be_string_maps(server, alert):
    q, port = server()
    status, body = post(port, {**PAYLOAD, "groupKey": "bad", "alerts": [alert]})
    assert status == 400 and "error" in body and q.size() == 0
    assert AlertQueue().offer({**PAYLOAD, "alerts": [alert]}) == "invalid"


def test_common_labels_must_be_a_string_map():
    assert AlertQueue().offer({**PAYLOAD, "commonLabels": ["namespace"]}) == "invalid"


@pytest.mark.parametrize("host,token,ok", [
    # loopback needs one too: Docker Desktop forwards host.docker.internal to it (checked from a kind pod)
    ("127.0.0.1", None, False), ("::1", None, False), ("localhost", None, False),
    ("0.0.0.0", None, False), ("172.18.0.1", None, False), ("", None, False), ("myhost", None, False),
    ("127.0.0.1", TOKEN, True), ("0.0.0.0", TOKEN, True), ("172.18.0.1", TOKEN, True),
])
def test_every_bind_needs_a_token(host, token, ok):
    problem = webhook.bind_problem(host, token)
    assert (problem is None) == ok
    if not ok:
        assert "OPSPILOT_WEBHOOK_TOKEN" in problem and "secrets.token_urlsafe(32)" in problem


def test_serve_refuses_to_start_on_a_lan_address_without_token():
    with pytest.raises(webhook.WebhookConfigError, match="OPSPILOT_WEBHOOK_TOKEN"):
        webhook.serve(0, lambda payload: None, host="0.0.0.0", token=None)


def _cli_env(tmp_path, monkeypatch, token=None):
    monkeypatch.chdir(tmp_path)  # no .env here
    for k in ("OPSPILOT_WEBHOOK_TOKEN", "AGENT_WEBHOOK_HOST"):
        monkeypatch.delenv(k, raising=False)
    if token:
        monkeypatch.setenv("OPSPILOT_WEBHOOK_TOKEN", token)


def test_cli_serve_defaults_to_loopback_and_passes_the_token(tmp_path, monkeypatch, sim_store, approval_key):
    from agent.cli import main as agent_main

    _cli_env(tmp_path, monkeypatch, token=f"  {TOKEN}\n")

    class FakeLLM:  # no network: the preflight passes
        model = "fake"

        def __init__(self, *a, **k):
            pass

        def preflight(self):
            pass

    monkeypatch.setattr("agent.llm.AnthropicLLM", FakeLLM)
    seen = {}
    monkeypatch.setattr(webhook, "serve", lambda port, handle, host, token: seen.update(host=host, token=token))
    assert agent_main(["serve", "--backend", "sim", "--transport", "inprocess"]) == 0
    assert seen == {"host": "127.0.0.1", "token": TOKEN}


def test_cli_serve_refuses_lan_bind_without_token(tmp_path, monkeypatch, capsys, approval_key):
    from agent.cli import main as agent_main

    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(webhook, "serve", lambda *a, **k: pytest.fail("must not start"))
    assert agent_main(["serve", "--backend", "sim", "--transport", "inprocess", "--host", "0.0.0.0"]) == 2
    assert "OPSPILOT_WEBHOOK_TOKEN" in capsys.readouterr().out
