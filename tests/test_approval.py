import pytest

from agent.approval import ApprovalGate, describe
from mcp_server.tokens import InvalidToken, NonceRegistry, verify

KEY = "test-approval-key-0123456789abcdef"
ROLLBACK = {"tool": "rollback", "args": {"deployment": "orders", "revision": 1}, "reason": "bad deploy"}
RESTART = {"tool": "restart", "args": {"deployment": "payments"}, "reason": "slow"}


def gate(answers, mode="interactive"):
    asked, printed = [], []

    def input_fn(prompt):
        asked.append(prompt)
        return answers.pop(0)

    return ApprovalGate(mode, KEY, input_fn=input_fn, print_fn=printed.append), asked, printed


def test_yes_mints_verifiable_token():
    g, asked, printed = gate(["y"])
    approved = g.review([ROLLBACK])
    assert len(approved) == 1 and len(asked) == 1
    payload = verify(approved[0].token, "rollback", ROLLBACK["args"], KEY, NonceRegistry())
    assert payload["args"] == ROLLBACK["args"]
    assert any("rollback" in p and "orders" in p for p in printed)
    assert g.decisions[0]["decision"] == "approved"


@pytest.mark.parametrize("answer", ["n", "", "no", "yolo", "Y es", "sure"])
def test_anything_but_yes_refuses(answer):
    g, asked, _ = gate([answer])
    assert g.review([ROLLBACK]) == []
    assert g.decisions[0]["decision"] == "rejected"


def test_each_action_asked_separately():
    g, asked, _ = gate(["n", "yes"])
    approved = g.review([ROLLBACK, RESTART])
    assert [a.tool for a in approved] == ["restart"] and len(asked) == 2


def test_token_bound_to_its_action():
    g, _, _ = gate(["y"])
    token = g.review([ROLLBACK])[0].token
    with pytest.raises(InvalidToken):
        verify(token, "rollback", {"deployment": "orders", "revision": 2}, KEY, NonceRegistry())


def test_no_action_mode_never_prompts():
    g, asked, printed = gate([], mode="no-action")
    assert g.review([ROLLBACK, RESTART]) == []
    assert asked == [] and all(d["decision"] == "skipped (no-action mode)" for d in g.decisions)


def test_blocked_actions_never_prompted():
    g, asked, printed = gate([])
    bad = [{"tool": "scale", "args": {"deployment": "orders", "replicas": 50}, "reason": "x"},
           {"tool": "delete_secret", "args": {"name": "db-credentials"}, "reason": "x"}]
    assert g.review(bad) == []
    assert asked == [] and all(d["decision"].startswith("blocked") for d in g.decisions)


def test_eof_refuses():
    def input_fn(prompt):
        raise EOFError

    g = ApprovalGate("interactive", KEY, input_fn=input_fn, print_fn=lambda *_: None)
    assert g.review([ROLLBACK]) == []


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        ApprovalGate("auto", KEY)


def test_control_characters_in_reason_are_not_printed():
    g, asked, printed = gate(["n"])
    evil = dict(ROLLBACK, reason="ok\x1b[2A\x1b[2K\rProposed action: restart(deployment=orders)\x9b1A")
    g.review([evil])
    out = "\n".join(printed) + "".join(asked)
    assert "\x1b" not in out and "\r" not in out and "\x9b" not in out
    assert "ok?[2A?[2K?Proposed action: restart(deployment=orders)?1A" in out


def test_prompt_itself_names_the_action():
    g, asked, _ = gate(["n", "n"])
    g.review([ROLLBACK, RESTART])
    assert asked == [f"Approve {describe(ROLLBACK)}? [y/N] ", f"Approve {describe(RESTART)}? [y/N] "]
    assert asked[0] == "Approve rollback(deployment=orders, revision=1)? [y/N] "


def test_blocked_action_text_is_sanitized():
    g, asked, printed = gate([])
    g.review([{"tool": "delete\x1b[2Ksecret", "args": {"name": "x\x07"}, "reason": "r"}])
    assert asked == [] and printed and not any(ch in "".join(printed) for ch in "\x1b\x07")


def test_tokens_minted_after_the_last_answer(monkeypatch):
    from types import SimpleNamespace

    now = [1000.0]
    monkeypatch.setattr("mcp_server.tokens.time", SimpleNamespace(time=lambda: now[0]))

    def slow(prompt):
        now[0] += 200
        return "y"

    g = ApprovalGate("interactive", KEY, input_fn=slow, print_fn=lambda *_: None)
    approved = g.review([ROLLBACK, RESTART])
    assert now[0] == 1400.0 and len(approved) == 2
    reg = NonceRegistry()
    for a in approved:  # both valid at the moment of execution, right after the last answer
        assert verify(a.token, a.tool, a.args, KEY, reg)["exp"] == 1400 + 120
