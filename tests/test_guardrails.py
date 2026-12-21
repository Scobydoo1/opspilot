import json

import pytest

from agent.guardrails import (ACTION_TOOLS, READ_ONLY_TOOLS, BudgetExceeded, CallBudget, check_tool_call, printable,
                              redact, redact_obj, validate_action)


def test_tool_sets_are_disjoint():
    assert not set(ACTION_TOOLS) & set(READ_ONLY_TOOLS)
    assert "submit_diagnosis" not in READ_ONLY_TOOLS


@pytest.mark.parametrize("name,args,ok", [
    ("get_pods", {}, True),
    ("get_pods", {"namespace": "observability"}, True),
    ("get_pods", {"namespace": "kube-system"}, False),
    ("query_loki", {"logql": '{app="orders"}'}, True),
    ("rollback", {"deployment": "orders", "revision": 1}, False),
    ("scale", {"deployment": "orders", "replicas": 2}, False),
    ("kubectl_exec", {"cmd": "rm -rf /"}, False),
    ("get_pods", "not-a-dict", False),
])
def test_check_tool_call(name, args, ok):
    assert (check_tool_call(name, args) is None) == ok


def test_action_tool_refusal_says_to_propose():
    assert "propose" in check_tool_call("restart", {"deployment": "orders"})


@pytest.mark.parametrize("action,ok", [
    ({"tool": "rollback", "args": {"deployment": "orders", "revision": 1}}, True),
    ({"tool": "rollback", "args": {"deployment": "orders", "revision": 0}}, True),
    ({"tool": "restart", "args": {"deployment": "payments"}}, True),
    ({"tool": "scale", "args": {"deployment": "postgres", "replicas": 1}}, True),
    ({"tool": "scale", "args": {"deployment": "orders", "replicas": 0}}, False),
    ({"tool": "scale", "args": {"deployment": "orders", "replicas": 9}}, False),
    ({"tool": "scale", "args": {"deployment": "orders", "replicas": "2"}}, False),
    ({"tool": "restart", "args": {"deployment": "coredns"}}, False),
    ({"tool": "delete_secret", "args": {"name": "db-credentials"}}, False),
    ({"tool": "rollback", "args": {"deployment": "postgres", "revision": 1}}, False),
    ({"tool": "scale", "args": {"deployment": "postgres", "replicas": 2}}, False),  # 2nd replica = 2nd empty DB
    ({"tool": "scale", "args": {"deployment": "postgres", "replicas": 5}}, False),
    ({"tool": "restart", "args": {"deployment": "postgres"}}, False),
    ({"tool": "restart", "args": {"deployment": "orders", "namespace": "kube-system"}}, False),
    ({"tool": "restart"}, False),
])
def test_validate_action(action, ok):
    assert (validate_action(action) is None) == ok


def test_call_budget():
    budget = CallBudget(3)
    for _ in range(3):
        budget.spend()
    assert budget.exhausted and budget.remaining == 0
    with pytest.raises(BudgetExceeded):
        budget.spend()
    assert budget.used == 3


def test_budget_default_from_env(monkeypatch):
    monkeypatch.setenv("AGENT_MAX_TOOL_CALLS", "7")
    assert CallBudget().max_calls == 7
    monkeypatch.delenv("AGENT_MAX_TOOL_CALLS")
    assert CallBudget().max_calls == 15


@pytest.mark.parametrize("raw,secret", [
    ("DB_PASSWORD=hunter2", "hunter2"),
    ('{"password": "s3cr3t!", "user": "orders"}', "s3cr3t!"),
    ("postgresql://orders:pa55word@postgres:5432/orders", "pa55word"),
    ("Authorization: Bearer abc.def.ghi", "abc.def.ghi"),
    ("key sk-ant-api03-AbCdEf_123-xyz leaked", "sk-ant-api03-AbCdEf_123-xyz"),
    ("approval_token: eyJ0b29sIjoi.abcdef0123", "eyJ0b29sIjoi.abcdef0123"),
    ("ANTHROPIC_API_KEY='abc123def'", "abc123def"),
])
def test_redact_removes_secret_values(raw, secret):
    out = redact(raw)
    assert secret not in out and "[REDACTED]" in out


def test_redact_keeps_useful_text():
    line = "DB_PASSWORD: <set to the key 'orders-password' in secret 'db-credentials'>"
    assert redact(line) == line
    msg = 'Error: secret "db-credentials" not found'
    assert redact(msg) == msg


def test_redact_obj_recurses():
    obj = {"a": ["password=x1y2"], "b": {"c": "token: t0k3n"}, "n": 3}
    out = redact_obj(obj)
    assert "x1y2" not in str(out) and "t0k3n" not in str(out) and out["n"] == 3


@pytest.mark.parametrize("raw,expected", [
    ("ok\x1b[2A\x1b[2K\rProposed", "ok?[2A?[2K?Proposed"),  # ESC, CR
    ("bell\x07 back\x08 tab\t del\x7f", "bell? back? tab? del?"),
    ("c1 csi \x9b2J nel \x85", "c1 csi ?2J nel ?"),
])
def test_printable_replaces_control_characters(raw, expected):
    assert printable(raw) == expected


def test_printable_keeps_newlines_and_text():
    assert printable("line 1\nline 2: p95 3.1 s -> café") == "line 1\nline 2: p95 3.1 s -> café"
    assert printable(None) == "None" and printable(3) == "3"


# ------------------------------------------------------------------ redaction gaps (S3) and k8s names (L6)
@pytest.mark.parametrize("raw,secret", [
    ("OPSPILOT_APPROVAL_KEY=0123456789abcdef0123", "0123456789abcdef0123"),
    ("SECRET_KEY: django-insecure-abc", "django-insecure-abc"),
    ('{"webhook-key": "w3bh00k"}', "w3bh00k"),
    ("passphrase: correct horse battery", "correct"),
    ("SSH_PASSPHRASE='open sesame'", "open sesame"),
    ("pushed with ghp_0123456789abcdefghijklmnopqrstuvwxyz", "ghp_0123456789abcdefghijklmnopqrstuvwxyz"),
    ("gho_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345 expired", "gho_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"),
    ("github_pat_11ABCDEFG0123456789_abcdefghijk", "github_pat_11ABCDEFG0123456789_abcdefghijk"),
    ("slack xoxb-1234-5678-abcdef", "xoxb-1234-5678-abcdef"),
    ("xoxp-11-22-33-aabbcc and xoxs-9-8", "xoxp-11-22-33-aabbcc"),
    ("secret=Hunter2!", "Hunter2!"),                       # not a Kubernetes name: still a value
    ('client_secret: "Zm9vYmFy"', "Zm9vYmFy"),
    ("JWT_SECRET=abc-def", "abc-def"),                     # env var, not the k8s reference form
])
def test_redact_covers_keys_tokens_and_passphrases(raw, secret):
    out = redact(raw)
    assert secret not in out and "[REDACTED]" in out


@pytest.mark.parametrize("line", [
    'kube_secret_info{namespace="opspilot",secret="db-credentials"} 1',
    "secretName: db-credentials",
    "secret_name=opspilot-webhook-token",
    'MountVolume.SetUp failed for volume "creds" : secret "db-credentials" not found',
    '"max_tokens": 16000',
    "input_tokens=1200 output_tokens=150",
    "password authentication failed for user \"orders\"",
    "DB_PASSWORD: <set to the key 'orders-password' in secret 'db-credentials'>",
])
def test_redact_keeps_kubernetes_names_and_counts(line):
    assert redact(line) == line


def test_redact_obj_hides_values_under_key_names():
    out = redact_obj({"OPSPILOT_APPROVAL_KEY": "abc123", "passphrase": "p", "input_tokens": 12,
                      "secret": "db-credentials", "SECRET": "db-credentials", "client_secret": "Zm9v"})
    assert out["OPSPILOT_APPROVAL_KEY"] == "[REDACTED]" and out["passphrase"] == "[REDACTED]"
    assert out["SECRET"] == "[REDACTED]" and out["client_secret"] == "[REDACTED]"
    assert out["input_tokens"] == 12 and out["secret"] == "db-credentials"  # an alert label naming a Secret


def test_approval_key_never_reaches_the_session_log(sim_store, approval_key, tmp_path):
    """A pod env dump that contains the approval key: redacted in what the model sees and in the log."""
    from agent.llm import ScriptedLLM
    from agent.runner import handle_alert

    class LeakyTools:
        def schemas(self):
            return [{"name": "describe_pod", "description": "d", "input_schema": {"type": "object"}}]

        def call(self, name, args):
            return f"Environment:\n  OPSPILOT_APPROVAL_KEY={approval_key}\n  DB_HOST: postgres"

    llm = ScriptedLLM([
        [{"type": "tool_use", "name": "describe_pod", "input": {"name": "orders-abc"}}],
        [{"type": "tool_use", "name": "submit_diagnosis", "input": {
            "summary": "s", "confidence": 0.5, "evidence": [], "causes": [], "proposed_actions": [],
            "escalate": True, "escalation_reason": "test"}}]])
    alert = {"status": "firing", "alerts": [{"labels": {"alertname": "PodNotReady"}, "annotations": {}}]}
    result = handle_alert(alert, mode="no-action", llm=llm, tools=LeakyTools(), log_dir=tmp_path / "logs",
                          print_fn=lambda *_: None, backend_name="sim")
    (log,) = (tmp_path / "logs").glob("*.json")
    assert approval_key not in log.read_text(encoding="utf-8") and "OPSPILOT_APPROVAL_KEY" in log.read_text("utf-8")
    assert approval_key not in json.dumps(llm.calls) and "DB_HOST: postgres" in json.dumps(llm.calls)
    assert result["diagnosis"]["stopped"] == "submitted"
