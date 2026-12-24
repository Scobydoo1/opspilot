"""system.yaml is the one place that names the system OpsPilot looks after."""

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

from agent.guardrails import check_tool_call, validate_action
from agent.loop import build_tools, load_system_prompt
from agent.tool_client import MCPTools
from mcp_server.backends import get_backend
from mcp_server.backends.k8s import K8sBackend
from mcp_server.backends.sim import SimBackend
from mcp_server.system import SystemConfigError, load, system

ROOT = Path(__file__).resolve().parents[1]
SHOP = ROOT / "tests" / "fixtures" / "system_shop.yaml"


def model_view() -> dict:
    with MCPTools.inprocess(SimBackend()) as t:
        return {"system_prompt": load_system_prompt(), "tools": build_tools(t.schemas())}


@pytest.fixture
def shop(monkeypatch):
    monkeypatch.setenv("OPSPILOT_SYSTEM", str(SHOP))
    return system()


# ------------------------------------------------------------ the sample system: nothing the model sees changed
def test_the_model_sees_exactly_what_the_published_eval_measured():
    """If this fails, the published accuracy no longer describes the agent: run the evals again."""
    frozen = json.loads((ROOT / "tests/fixtures/model_view_sample.json").read_text(encoding="utf-8"))
    assert model_view() == frozen


@pytest.mark.parametrize("run", ["2026-12-22-k8s-claude-haiku-5-5-2", "2026-12-22-sim-claude-haiku-5-5-2"])
def test_the_prompt_has_the_hash_recorded_with_the_published_results(run):
    meta = json.loads((ROOT / "evals" / "results" / run / "meta.json").read_text(encoding="utf-8"))
    assert hashlib.sha256(load_system_prompt().encode("utf-8")).hexdigest() == meta["prompt_sha256"]


# ------------------------------------------------------------ another system
def test_another_system_leaves_no_trace_of_the_sample(shop):
    view = json.dumps(model_view(), ensure_ascii=False)
    left = sorted({w for w in re.findall(r"[\w-]+", view) if w in {
        "gateway", "orders", "payments", "postgres", "Postgres", "db-credentials", "opspilot", "db_connection_errors_total"}})
    assert left == [] and "{{" not in view
    prompt = load_system_prompt()
    assert "namespace `shop`" in prompt and "`web`, `cart` or `redis`" in prompt and "both services" in prompt
    submit = model_view()["tools"][-1]["input_schema"]["properties"]
    assert submit["proposed_actions"]["items"]["properties"]["deployment"]["enum"] == ["web", "cart", "redis"]
    assert submit["causes"]["items"]["properties"]["component"]["enum"] == ["web", "cart", "redis", "redis-auth", "alerting"]


def test_actions_and_reads_are_limited_to_the_configured_system(shop):
    def problem(tool, **args):
        return validate_action({"tool": tool, "args": args})

    assert problem("restart", deployment="cart") is None
    assert "'orders' is not one of web, cart, redis" in problem("restart", deployment="orders")
    assert problem("scale", deployment="redis", replicas=1) is None
    assert "exactly 1" in problem("scale", deployment="redis", replicas=2)
    assert "not allowed on redis" in problem("restart", deployment="redis")
    assert check_tool_call("get_pods", {"namespace": "shop"}) is None
    assert "not allowed" in check_tool_call("get_pods", {"namespace": "opspilot"})


def test_the_cluster_backend_uses_the_configured_names(shop):
    calls = []

    def runner(argv, **kw):
        calls.append(argv)
        import subprocess
        return subprocess.CompletedProcess(argv, 0, '{"items": []}', "")

    backend = K8sBackend(runner=runner)
    backend.get_pods()
    backend.rollout_history("redis")
    assert all(argv[:3] == ["kubectl", "-n", "shop"] for argv in calls)
    assert any("statefulset/redis" in argv for argv in calls)
    assert "not an OpsPilot workload" in backend.rollout_history("orders")


def test_alerts_come_from_the_configured_namespace_and_label(shop):
    import httpx

    from agent.alertsource import active_alerts, to_payload
    from agent.webhook import AlertQueue

    seen = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json=[])))
    active_alerts(client, "http://am")
    assert seen[0].url.params.get_list("filter") == ['namespace="shop"', 'team="shop-oncall"']
    assert to_payload([], "g")["commonLabels"] == {"namespace": "shop"}
    offer = lambda ns: AlertQueue().offer({"status": "firing", "groupKey": "g", "commonLabels": {"namespace": ns}, "alerts": [{"labels": {}}]})
    assert offer("shop") == "queued" and offer("opspilot") == "ignored"


def test_the_setting_is_read_when_used_not_at_import(monkeypatch):
    """.env is loaded after the modules are imported; a system chosen there must still count."""
    assert system().namespace == "opspilot"
    monkeypatch.setenv("OPSPILOT_SYSTEM", "tests/fixtures/system_shop.yaml")  # relative to the repo, whatever the cwd
    monkeypatch.chdir(ROOT / "tests")
    assert system().namespace == "shop"


# ------------------------------------------------------------ a wrong file is refused, not guessed at
GOOD = SHOP.read_text(encoding="utf-8") if SHOP.exists() else ""


@pytest.mark.parametrize("old, new, message", [
    ("namespace: shop\n", "namespace: kube-system\n", "kube-system"),
    ("namespace: shop\n", "namespace: 'shop; rm'\n", "namespace"),
    ("namespace: shop\n", "", "namespace"),
    ("kind: statefulset", "kind: daemonset", "daemonset"),
    ("workloads:", "worklods:", "worklods"),
    ("single_replica: true", "singel_replica: true", "singel_replica"),
    ("  web:", "  'web --all':", "web --all"),
    ("secrets: [redis-auth", "secrets: [cart", "cart"),
    ("database: redis", "database: mongo", "mongo"),
    ("alert_label: {team: shop-oncall}", "alert_label: {}", "alert_label"),
])
def test_a_mistake_in_the_file_stops_with_a_reason(tmp_path, old, new, message):
    assert GOOD.count(old) >= 1, old
    bad = tmp_path / "system.yaml"
    bad.write_text(GOOD.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(SystemConfigError, match=re.escape(message)):
        load(bad)


def test_a_statefulset_is_protected_unless_the_file_says_otherwise(tmp_path):
    text = GOOD.replace(", single_replica: true", "")
    p = tmp_path / "s.yaml"
    p.write_text(text, encoding="utf-8")
    assert load(p).protected == ("redis",)
    p.write_text(text.replace("kind: statefulset", "kind: statefulset, single_replica: false"), encoding="utf-8")
    assert load(p).protected == ()


def test_a_missing_file_and_a_contradicting_namespace_are_refused(monkeypatch):
    monkeypatch.setenv("OPSPILOT_SYSTEM", "nowhere.yaml")
    with pytest.raises(SystemConfigError, match="nowhere.yaml"):
        system()
    monkeypatch.setenv("OPSPILOT_SYSTEM", str(SHOP))
    monkeypatch.setenv("OPSPILOT_NAMESPACE", "opspilot")
    with pytest.raises(SystemConfigError, match="OPSPILOT_NAMESPACE"):
        system()


def test_the_tools_process_is_told_which_system_to_use(monkeypatch):
    from agent.tool_client import child_environment

    assert child_environment({"OPSPILOT_SYSTEM": "x.yaml"}) == {"OPSPILOT_SYSTEM": "x.yaml"}


def test_the_cli_reports_a_bad_file_in_one_line(monkeypatch, capsys):
    from agent.cli import main

    monkeypatch.setenv("OPSPILOT_SYSTEM", "nowhere.yaml")
    assert main(["check"]) == 2
    assert "nowhere.yaml" in capsys.readouterr().out


def test_the_simulator_eval_and_demo_refuse_another_system(shop, capsys):
    """They inject faults into the sample; the agent would be watching a different namespace."""
    from agent.cli import main as agent_main
    from evals import check_fix, run_eval

    spec = importlib.util.spec_from_file_location("demo_script_system", ROOT / "scripts" / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    for main, argv in ((run_eval.main, ["--backend", "sim", "--runs", "1", "--incidents", "INC-02"]),
                       (check_fix.main, ["INC-02"]), (demo.main, []), (agent_main, ["--backend", "sim", "--from-sim"])):
        assert main(argv) == 2
        assert "sample system only" in capsys.readouterr().out
    with pytest.raises(SystemConfigError, match="sample system only"):
        get_backend("sim")


def test_no_agent_or_tool_code_names_the_sample_services():
    """The names live in system.yaml; the simulator, chaos and evals are the sample system itself."""
    allowed = {"mcp_server/backends/sim.py", "mcp_server/backends/sim_query.py"}
    hits = [f"{p.relative_to(ROOT).as_posix()}:{i}" for d in ("agent", "mcp_server") for p in (ROOT / d).rglob("*.py")
            if p.relative_to(ROOT).as_posix() not in allowed
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            if not line.lstrip().startswith("#") and re.search(r"""["'](gateway|orders|payments|postgres|db-credentials)["']""", line)]
    assert hits == []
