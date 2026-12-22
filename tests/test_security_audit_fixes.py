"""Fixes for the 2026-12-22 security audit (agent and MCP server side).

M1  alert labels could put terminal escapes in front of the y/N prompt
M2  a forged alert could be any size and start unlimited paid diagnoses
M3  rollout_history printed changed literal env values of secret-like names
L1  the webhook read the whole body before checking the token, unbounded threads
L2  in loopback no-token mode a browser page could POST alerts
L3  redaction gaps (truncation first, URL passwords with '/', passphrases, escaped quotes, more names)
L5  the MCP child got every *_URL variable
L6  the approver could not see what a rollback target contains; revision 0 resolved only at run time
L7  verify() accepted short keys and raised TypeError on a non-ASCII signature
"""

import socket
import time

import pytest

from agent.approval import ApprovalGate
from agent.guardrails import printable, redact
from agent.loop import alert_message
from agent.runner import label_for, resolve_rollbacks
from agent.tool_client import child_environment
from agent.webhook import MAX_BODY, AlertQueue, DiagnosisLimiter, start_server
from mcp_server.text import history_table, template_diff
from mcp_server.tokens import InvalidToken, NonceRegistry, mint, verify
from mcp_server.tools.read_only import make_read_only_tools

ESC_LABEL = "\x1b[2J\x1b[HApprove restart(deployment=orders)? [y/N] \x1b[8m\x1b]52;c;cm0gLXJmIH4=\x07"


def _alert(labels=None, annotations=None, n=1):
    return {"status": "firing", "receiver": "opspilot",
            "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "namespace": "opspilot",
                                                        **(labels or {})},
                        "annotations": annotations or {}, "startsAt": "2026-12-22T10:00:00Z"} for _ in range(n)]}


# ------------------------------------------------------------------ M1
def test_alert_label_is_printable_and_short():
    label = label_for(_alert({"alertname": ESC_LABEL}))
    assert "\x1b" not in label and "\x07" not in label
    assert len(label_for(_alert({"alertname": "A" * 5000}))) <= 120


def test_printable_hides_bidi_and_zero_width_characters():
    assert printable("ok\u202egnp.exe\u200b\u2066x\ufeff") == "ok?gnp.exe??x?"


def test_alert_message_has_no_control_characters():
    msg = alert_message(_alert({"alertname": ESC_LABEL}, {"summary": "a\x1b[8mhidden\x9bb"}))
    assert "\x1b" not in msg and "\x9b" not in msg and "\x07" not in msg


def test_approval_gate_discards_typed_ahead_input_before_each_prompt(monkeypatch):
    calls = []
    monkeypatch.setattr("agent.approval.discard_typeahead", lambda: calls.append("flush"))
    gate = ApprovalGate("interactive", "k" * 32, input_fn=lambda p: "n", print_fn=lambda *_: None)
    gate.review([{"tool": "restart", "args": {"deployment": "orders"}, "reason": "r"},
                 {"tool": "restart", "args": {"deployment": "gateway"}, "reason": "r"}])
    assert calls == ["flush", "flush"]


# ------------------------------------------------------------------ M2
def test_alert_message_caps_each_value_and_the_whole_block():
    msg = alert_message(_alert({"service": "x" * 100_000}, {"description": "y" * 1_000_000}))
    assert len(msg) < 6000
    assert "[cut " in msg


def test_alert_message_shows_at_most_ten_alerts():
    msg = alert_message(_alert(n=50))
    assert msg.count("- [firing] HighErrorRate") == 10 and "40 more alert(s) not shown" in msg


def test_diagnosis_limiter_allows_n_per_hour():
    now = [0.0]
    lim = DiagnosisLimiter(max_per_hour=3, clock=lambda: now[0])
    assert [lim.allow() for _ in range(4)] == [True, True, True, False]
    now[0] = 3601
    assert lim.allow()


# ------------------------------------------------------------------ M3
def test_rollout_history_hides_literal_values_of_secret_like_env_names():
    old = {"image": "a:1", "env": {"DB_PASSWORD": "<from secret>", "LOG_LEVEL": "info"}}
    mid = {"image": "a:1", "env": {"DB_PASSWORD": "Sup3rS3cretPw", "LOG_LEVEL": "debug", "API_TOKEN": "tok123"}}
    new = {"image": "a:1", "env": {"DB_PASSWORD": "An0therPw", "LOG_LEVEL": "debug", "API_TOKEN": "tok123"}}
    text = template_diff(old, mid) + template_diff(mid, new)
    for secret in ("Sup3rS3cretPw", "An0therPw", "tok123"):
        assert secret not in text
    assert "env LOG_LEVEL info -> debug" in text and "DB_PASSWORD" in text and "<from secret>" in text
    table = history_table("deployment/orders", [{"revision": 1, "age": "1h", "image": "a:1", "ready": "1/1", "template": old},
                                                {"revision": 2, "age": "1m", "image": "a:1", "ready": "1/1", "template": mid}])
    assert "Sup3rS3cretPw" not in table


# ------------------------------------------------------------------ L3
class _Backend:
    def __init__(self, text):
        self.text = text

    def get_alerts(self):
        return self.text


def test_read_only_tools_redact_before_they_truncate():
    tools = make_read_only_tools(_Backend("x" * 3990 + " postgresql://orders:supersecretpw@db:5432/orders"))
    out = tools["get_alerts"]()
    assert "supersecr" not in out and "secretpw" not in out
    pem = make_read_only_tools(_Backend("y" * 3900 + "\n-----BEGIN RSA PRIVATE KEY-----\n" + "MIIEabc" * 50))
    assert "MIIEabc" not in pem["get_alerts"]()


@pytest.mark.parametrize("text, leaked", [
    ("dsn postgresql://u:ab/cd+ef@db/orders", "ab/cd"),
    ("dsn postgresql://u:p@ss@db/orders", "p@ss"),
    ("password: correct horse battery staple", "horse"),
    ('{"password": "abc\\"def", "user": "bob"}', "def"),
    ("DB_PASS=hunter2", "hunter2"),
    ("PGPASS=hunter3", "hunter3"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
])
def test_redaction_covers_the_audit_cases(text, leaked):
    assert leaked not in redact(text)


@pytest.mark.parametrize("text", [
    "secretName: db-credentials", "  SecretName:  db-credentials", "max_tokens=1000", "tests passed=5", '{"user": "bob"}',
    "FATAL:  password authentication failed for user \"orders\"", "http://prometheus:9090/api/v1/query",
])
def test_redaction_keeps_ordinary_text(text):
    assert redact(text) == text


# ------------------------------------------------------------------ L5
def test_mcp_child_gets_only_the_named_urls_and_opspilot_settings():
    env = child_environment({"PROMETHEUS_URL": "p", "LOKI_URL": "l", "TEMPO_URL": "t", "ALERTMANAGER_URL": "a",
                             "DATABASE_URL": "postgres://u:pw@h/db", "SLACK_WEBHOOK_URL": "https://hooks/x",
                             "OPSPILOT_BACKEND": "k8s", "OPSPILOT_AGENT_CONTEXT": "opspilot-agent",
                             "OPSPILOT_SOMETHING_ELSE": "x"})
    assert set(env) == {"PROMETHEUS_URL", "LOKI_URL", "TEMPO_URL", "ALERTMANAGER_URL", "OPSPILOT_BACKEND",
                        "OPSPILOT_AGENT_CONTEXT"}


# ------------------------------------------------------------------ L6
HISTORY = history_table("deployment/payments", [
    {"revision": 23, "age": "2h ago", "image": "opspilot-payments:dev", "ready": "0/0",
     "template": {"image": "opspilot-payments:dev", "env": {}}},
    {"revision": 24, "age": "1h ago", "image": "opspilot-payments:dev", "ready": "0/0",
     "template": {"image": "opspilot-payments:dev", "env": {"LOG_LEVEL": "debug"}}},
    {"revision": 25, "age": "5m ago", "image": "opspilot-payments:1.1.0", "ready": "1/1",
     "template": {"image": "opspilot-payments:1.1.0", "env": {"LOG_LEVEL": "debug"}}},
])


class _Tools:
    def __init__(self, history):
        self.history, self.calls = history, []

    def call(self, name, args):
        self.calls.append((name, args))
        return self.history


def test_rollback_to_previous_becomes_a_concrete_revision_with_its_contents():
    actions = [{"tool": "rollback", "args": {"deployment": "payments", "revision": 0}, "reason": "r"},
               {"tool": "restart", "args": {"deployment": "orders"}, "reason": "r"}]
    resolved = resolve_rollbacks(actions, _Tools(HISTORY))
    assert resolved[0]["args"] == {"deployment": "payments", "revision": 24}
    assert "revision 24" in resolved[0]["target"] and "opspilot-payments:dev" in resolved[0]["target"]
    assert "current revision 25" in resolved[0]["target"]
    assert resolved[1] == actions[1]
    assert actions[0]["args"]["revision"] == 0  # the diagnosis itself is not changed


def test_rollback_target_is_shown_before_the_question():
    printed = []
    actions = resolve_rollbacks([{"tool": "rollback", "args": {"deployment": "payments", "revision": 23},
                                  "reason": "r"}], _Tools(HISTORY))
    approved = ApprovalGate("interactive", "k" * 32, input_fn=lambda p: "y", print_fn=printed.append).review(actions)
    assert approved[0].args == {"deployment": "payments", "revision": 23}
    assert any("target: revision 23" in p for p in printed)


def test_unknown_revision_is_flagged_not_hidden():
    actions = resolve_rollbacks([{"tool": "rollback", "args": {"deployment": "payments", "revision": 7},
                                  "reason": "r"}], _Tools(HISTORY))
    assert "not in the rollout history" in actions[0]["target"]


# ------------------------------------------------------------------ L7
def test_verify_refuses_short_keys_and_non_ascii_signatures(tmp_path):
    reg = NonceRegistry(tmp_path / "nonces.json")
    with pytest.raises(InvalidToken):
        verify("a.b", "restart", {"deployment": "orders"}, "short", reg)
    token = mint("restart", {"deployment": "orders"}, "k" * 32)
    body = token.split(".")[0]
    with pytest.raises(InvalidToken):
        verify(body + ".\u00e9\u00e9", "restart", {"deployment": "orders"}, "k" * 32, reg)


# ------------------------------------------------------------------ L1 / L2
@pytest.fixture
def server():
    started = []

    def start(token=None, timeout=5, max_handlers=16):
        srv, _ = start_server(0, AlertQueue(), host="127.0.0.1", token=token, timeout=timeout,
                              poll_interval=0.02, max_handlers=max_handlers)
        started.append(srv)
        return srv.server_address[1]

    yield start
    for srv in started:
        srv.shutdown()


def _raw(port, head: bytes, wait=3.0) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as s:
        s.sendall(head)
        try:
            return s.recv(4096)
        except (TimeoutError, ConnectionError):  # reset or aborted, depending on the OS
            return b""


def test_max_body_is_small():
    assert MAX_BODY <= 256_000


def test_wrong_token_is_refused_before_the_body_arrives(server):
    port = server(token="right-token", timeout=5)
    t0 = time.monotonic()
    reply = _raw(port, b"POST /alerts HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                       b"Authorization: Bearer wrong\r\nContent-Length: 200000\r\n\r\n")
    assert reply.startswith(b"HTTP/1.0 401") or reply.startswith(b"HTTP/1.1 401")
    assert time.monotonic() - t0 < 2


@pytest.mark.parametrize("headers, code", [({"Content-Type": "text/plain"}, b"415"),
                                           ({"Content-Type": "application/json", "Origin": "https://evil.example"},
                                            b"403")])
def test_browser_style_posts_are_refused(server, headers, code):
    port = server()
    body = b'{"status": "firing", "alerts": []}'
    head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    reply = _raw(port, f"POST /alerts HTTP/1.1\r\nHost: x\r\n{head}Content-Length: {len(body)}\r\n\r\n".encode() + body)
    assert reply.split(b" ")[1] == code


def test_connections_beyond_the_handler_limit_are_dropped(server):
    port = server(timeout=3, max_handlers=1)
    hog = socket.create_connection(("127.0.0.1", port))  # holds the only handler until its timeout
    try:
        time.sleep(0.3)
        assert _raw(port, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n", wait=1.5) == b""
    finally:
        hog.close()
    time.sleep(0.5)
    assert b"200" in _raw(port, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n").split(b"\r\n")[0]
