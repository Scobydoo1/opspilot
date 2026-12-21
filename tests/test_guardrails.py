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
