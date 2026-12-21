"""What the agent's read-only tools show must not name the injected fault.

Runs every chaos scenario on the sim backend and scans the tool outputs the
agent would get for words that give the injection away (review A, Important 3).
"""

import re

import pytest

from chaos.executor import SimExecutor
from chaos.scenarios import list_scenarios
from mcp_server.backends.sim import SimBackend
from mcp_server.tools.read_only import make_read_only_tools
from simcluster import observe
from simcluster.state import APP_NAMES, WORKLOAD_NAMES

# "fault" only at a word start, so "default" does not count
GIVEAWAY = re.compile(r"\b(chaos\w*|buggy|inject\w*|fault\w*)", re.IGNORECASE)


def agent_view(store) -> dict[str, str]:
    tools = make_read_only_tools(SimBackend(store))
    out = {
        "get_pods": tools["get_pods"](),
        "get_alerts": tools["get_alerts"](),
        'query_loki {namespace="opspilot"}': tools["query_loki"](logql='{namespace="opspilot"}', minutes=15),
        "query_prometheus no-data hint": tools["query_prometheus"](promql="node_load1"),
        "find_slow_traces gateway": tools["find_slow_traces"](service="gateway", min_duration_ms=0, limit=5),
    }
    for app in APP_NAMES + ("postgres",):
        out[f'query_loki {{app="{app}"}}'] = tools["query_loki"](logql=f'{{app="{app}"}}', minutes=15)
    for pod in observe.pods(store.load()):
        out[f"describe_pod {pod.name}"] = tools["describe_pod"](name=pod.name)
    for workload in WORKLOAD_NAMES:
        out[f"rollout_history {workload}"] = tools["rollout_history"](deployment=workload)
    return out


def giveaways(view: dict[str, str]) -> dict[str, list[str]]:
    return {name: sorted(set(GIVEAWAY.findall(text))) for name, text in view.items() if GIVEAWAY.search(text)}


def test_scanner_catches_the_words():
    assert giveaways({"x": "env +CHAOS_LATENCY_MS=3000", "y": "image dev -> buggy", "z": "default ok"}) == {
        "x": ["CHAOS_LATENCY_MS"], "y": ["buggy"]}


@pytest.mark.parametrize("scenario", list_scenarios(), ids=lambda s: s.id)
def test_read_only_tools_do_not_name_the_injected_fault(sim_store, monkeypatch, scenario):
    monkeypatch.setenv("TOOL_MAX_CHARS", "1000000")  # scan everything, not only what fits the default budget
    executor = SimExecutor(sim_store)
    for op in scenario.inject:
        executor.apply(op)
    assert giveaways(agent_view(sim_store)) == {}
