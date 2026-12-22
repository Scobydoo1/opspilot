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


def test_usage_text_counts_cached_input():
    from agent.runner import usage_text
    totals = {"input_tokens": 8, "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 500,
              "output_tokens": 1557}
    assert usage_text(totals) == "3508 input tokens (3000 read from cache), 1557 output tokens"
    assert usage_text({"input_tokens": 1200, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                       "output_tokens": 150}) == "1200 input tokens, 150 output tokens"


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
    "summary": "bad orders rollout", "confidence": 0.8, "evidence": ["image dev -> 1.1.0"],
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


# ------------------------------------------------------------------ credentials preflight in the CLI (L3, U2)
import pytest  # noqa: E402

from agent.llm import CredentialsError  # noqa: E402


class FailingLLM:
    def __init__(self, model=None, effort=None, **kw):
        self.model = model or "claude-sonnet-5-5"

    def preflight(self):
        raise CredentialsError(f"Claude credentials check failed for {self.model} (AuthenticationError: 401): "
                               "run `ant auth login` or set ANTHROPIC_API_KEY in .env")

    def create(self, *a, **k):
        raise AssertionError("no LLM call after a failed preflight")


class PassingLLM(FailingLLM):
    def preflight(self):
        pass


@pytest.mark.parametrize("argv", [
    ["--backend", "sim", "--from-alertmanager"],
    ["--backend", "sim", "--from-sim"],
    ["--backend", "sim", "--alert-file", "tests/fixtures/alert_inc02.json"],
    ["serve", "--backend", "sim"],
    ["check"],
])
def test_cli_stops_before_waiting_when_credentials_fail(sim_store, approval_key, monkeypatch, capsys, argv):
    monkeypatch.setenv("OPSPILOT_WEBHOOK_TOKEN", "test-webhook-token")  # serve refuses to start without one
    monkeypatch.setattr("agent.llm.AnthropicLLM", FailingLLM)
    monkeypatch.setattr("agent.alertsource.wait_for_alerts", lambda *a, **k: pytest.fail("must not wait"))
    monkeypatch.setattr("agent.webhook.serve", lambda *a, **k: pytest.fail("must not serve"))
    assert agent_main(argv + ["--transport", "inprocess"]) == 2
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and "ant auth login" in out[0] and "ANTHROPIC_API_KEY" in out[0]


def test_cli_check_passes(sim_store, approval_key, monkeypatch, capsys):
    monkeypatch.setattr("agent.llm.AnthropicLLM", PassingLLM)
    assert agent_main(["check"]) == 0
    assert "credentials work" in capsys.readouterr().out


def test_scripted_runs_skip_the_preflight(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent.llm.AnthropicLLM", FailingLLM)
    inject(sim_store, "INC-02")
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert agent_main(["--backend", "sim", "--from-sim", "--scripted", str(SCRIPT), "--transport", "inprocess",
                       "--log-dir", str(tmp_path)]) == 0


def test_cli_turns_an_api_auth_error_into_one_line(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    class AuthenticationError(Exception):
        __module__ = "anthropic"

    class ExpiresMidway(PassingLLM):
        def create(self, *a, **k):
            raise AuthenticationError("401 token expired")

    monkeypatch.setattr("agent.llm.AnthropicLLM", ExpiresMidway)
    inject(sim_store, "INC-02")
    assert agent_main(["--backend", "sim", "--from-sim", "--transport", "inprocess", "--log-dir", str(tmp_path)]) == 2
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert "AuthenticationError" in last and "ant auth login" in last


# ------------------------------------------------------------------ CLI hints (U6)
def test_from_sim_hint_names_the_sim_backend(sim_store, approval_key, tmp_path, capsys):
    assert agent_main(["--backend", "sim", "--from-sim", "--scripted", str(SCRIPT), "--transport", "inprocess",
                       "--log-dir", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "python -m chaos.cli --backend sim run INC-02" in out


# ------------------------------------------------------------------ exit code and serve (L10)
def test_cli_exits_3_when_an_approved_action_fails(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    inject(sim_store, "INC-02")
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr("mcp_server.backends.sim.SimBackend.rollback",
                        lambda self, deployment, revision: (_ for _ in ()).throw(RuntimeError("apiserver gone")))
    code = agent_main(["--backend", "sim", "--from-sim", "--scripted", str(SCRIPT), "--transport", "inprocess",
                       "--log-dir", str(tmp_path / "logs")])
    out = capsys.readouterr().out
    assert code == 3 and "error: rollback failed" in out and "action did not succeed" in out


def test_cli_exits_0_when_the_approved_action_works(sim_store, approval_key, tmp_path, monkeypatch):
    inject(sim_store, "INC-02")
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert agent_main(["--backend", "sim", "--from-sim", "--scripted", str(SCRIPT), "--transport", "inprocess",
                       "--log-dir", str(tmp_path / "logs")]) == 0


def test_serve_builds_a_fresh_llm_per_alert(sim_store, approval_key, tmp_path, monkeypatch):
    """A scripted LLM replays from the start for every alert instead of carrying on where it stopped."""
    llms, handled = [], []

    def fake_handle_alert(payload, llm=None, **kw):
        llms.append(llm)
        handled.append(llm._i)  # turns already replayed when the alert arrives
        llm.create("s", [], [])
        return {}

    def fake_serve(port, handle, host="127.0.0.1", token=None):
        handle({"alerts": []})
        handle({"alerts": []})

    monkeypatch.setenv("OPSPILOT_WEBHOOK_TOKEN", "test-webhook-token")  # serve refuses to start without one
    monkeypatch.setattr("agent.runner.handle_alert", fake_handle_alert)
    monkeypatch.setattr("agent.webhook.serve", fake_serve)
    assert agent_main(["serve", "--backend", "sim", "--scripted", str(SCRIPT), "--transport", "inprocess",
                       "--log-dir", str(tmp_path)]) == 0
    assert len(llms) == 2 and llms[0] is not llms[1]
    assert handled == [0, 0]  # both start at the script's first turn
