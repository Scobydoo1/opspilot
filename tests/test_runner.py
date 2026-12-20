"""End to end on the simulated cluster: chaos -> alert -> MCP tools -> scripted
LLM -> approval -> action through the MCP server -> healthy again."""

import json
from pathlib import Path

from agent.cli import main as agent_main
from agent.llm import ScriptedLLM
from agent.runner import format_diagnosis, handle_alert
from agent.tool_client import MCPTools
from chaos.executor import SimExecutor
from chaos.scenarios import load_scenario
from mcp_server.backends.sim import SimBackend
from simcluster import observe

SCRIPT = Path(__file__).parent / "fixtures" / "scripted_inc02.json"


def inject(store, sid):
    ex = SimExecutor(store)
    for op in load_scenario(sid).inject:
        ex.apply(op)


def test_mcp_tools_inprocess_lists_and_calls(sim_store, approval_key):
    with MCPTools.inprocess(SimBackend(sim_store)) as tools:
        names = {s["name"] for s in tools.schemas()}
        assert {"get_pods", "query_loki", "rollback"} <= names
        assert "postgres-0" in tools.call("get_pods", {})
        assert tools.call("rollback", {"deployment": "orders", "revision": 1, "approval_token": "x"}).startswith("REFUSED")


def test_inc02_end_to_end_with_approval(sim_store, approval_key, tmp_path):
    inject(sim_store, "INC-02")
    alert = observe.webhook_payload(sim_store.load())
    assert not observe.is_healthy(sim_store.load())
    printed = []
    with MCPTools.inprocess(SimBackend(sim_store)) as tools:
        result = handle_alert(alert, mode="interactive", llm=ScriptedLLM.from_file(SCRIPT), tools=tools,
                              input_fn=lambda prompt: "y", print_fn=printed.append, log_dir=tmp_path,
                              backend_name="sim", label="INC-02")
    assert result["diagnosis"]["causes"][0] == {"category": "bad_deploy", "component": "orders",
                                                "explanation": result["diagnosis"]["causes"][0]["explanation"]}
    assert len(result["actions"]) == 1 and "rolled back" in result["actions"][0]["result"]
    assert observe.is_healthy(sim_store.load())
    saved = json.loads(Path(result["log_path"]).read_text(encoding="utf-8"))
    assert saved["approvals"][0]["decision"] == "approved" and saved["actions"][0]["tool"] == "rollback"
    assert "approval_token" not in json.dumps(saved["actions"]) or "[REDACTED]" in json.dumps(saved["actions"])


def test_rejected_action_changes_nothing(sim_store, approval_key, tmp_path):
    inject(sim_store, "INC-02")
    alert = observe.webhook_payload(sim_store.load())
    with MCPTools.inprocess(SimBackend(sim_store)) as tools:
        result = handle_alert(alert, mode="interactive", llm=ScriptedLLM.from_file(SCRIPT), tools=tools,
                              input_fn=lambda prompt: "n", print_fn=lambda *_: None, log_dir=tmp_path,
                              backend_name="sim")
    assert result["actions"] == [] and not observe.is_healthy(sim_store.load())


def test_no_action_mode(sim_store, approval_key, tmp_path):
    inject(sim_store, "INC-02")
    alert = observe.webhook_payload(sim_store.load())

    def never(prompt):
        raise AssertionError("must not prompt")

    with MCPTools.inprocess(SimBackend(sim_store)) as tools:
        result = handle_alert(alert, mode="no-action", llm=ScriptedLLM.from_file(SCRIPT), tools=tools,
                              input_fn=never, print_fn=lambda *_: None, log_dir=tmp_path, backend_name="sim")
    assert result["actions"] == [] and result["diagnosis"]["proposed_actions"]


def test_cli_scripted_demo(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    inject(sim_store, "INC-02")
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    code = agent_main(["--backend", "sim", "--from-sim", "--scripted", str(SCRIPT), "--transport", "inprocess",
                       "--log-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0 and "bad_deploy" in out and "rolled back" in out
    assert observe.is_healthy(sim_store.load())


def test_format_diagnosis_strips_control_characters():
    esc = "\x1b[2K\r"
    d = {"summary": f"sum{esc}", "confidence": 0.5, "stopped": "submitted",
         "causes": [{"category": "bad_deploy", "component": "orders", "explanation": f"exp{esc}"}],
         "evidence": [f"ev{esc}"], "escalate": True, "escalation_reason": f"esc{esc}",
         "proposed_actions": [{"tool": "restart", "args": {"deployment": "orders"}, "reason": f"why{esc}"}]}
    out = format_diagnosis(d)
    assert "\x1b" not in out and "\r" not in out
    for word in ("sum?[2K?", "exp?[2K?", "ev?[2K?", "esc?[2K?", "why?[2K?"):
        assert word in out


TWO_ACTIONS = [[{"type": "tool_use", "name": "submit_diagnosis", "input": {
    "summary": "bad orders rollout", "confidence": 0.8, "evidence": ["image dev -> buggy"],
    "causes": [{"category": "bad_deploy", "component": "orders", "explanation": "revision 2 fails"}],
    "proposed_actions": [
        {"tool": "rollback", "deployment": "orders", "revision": 1, "replicas": None, "reason": "rev 1 was fine"},
        {"tool": "restart", "deployment": "payments", "revision": None, "replicas": None, "reason": "fresh pods"}],
    "escalate": False, "escalation_reason": ""}}]]


def test_slow_approver_tokens_still_valid(sim_store, approval_key, tmp_path, monkeypatch):
    """200 s between the first y and the second answer: both approved actions still run."""
    from types import SimpleNamespace

    now = [1_800_000_000.0]
    monkeypatch.setattr("mcp_server.tokens.time", SimpleNamespace(time=lambda: now[0]))
    asked = []

    def slow_human(prompt):
        asked.append(prompt)
        if len(asked) == 2:
            now[0] += 200  # reads the second proposal for 200 s (TTL is 120 s)
        return "y"

    inject(sim_store, "INC-02")
    alert = observe.webhook_payload(sim_store.load())
    with MCPTools.inprocess(SimBackend(sim_store)) as tools:
        result = handle_alert(alert, mode="interactive", llm=ScriptedLLM(TWO_ACTIONS), tools=tools,
                              input_fn=slow_human, print_fn=lambda *_: None, log_dir=tmp_path, backend_name="sim")
    assert len(asked) == 2 and [a["tool"] for a in result["actions"]] == ["rollback", "restart"]
    for a in result["actions"]:
        assert not a["result"].startswith("REFUSED"), a["result"]
