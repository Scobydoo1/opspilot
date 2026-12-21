import asyncio

import pytest

from mcp_server.backends.sim import SimBackend
from mcp_server.server import build_server
from mcp_server.tools.read_only import READ_ONLY_NAMES, make_read_only_tools
from simcluster import observe
from simcluster.ops import apply_op


@pytest.fixture
def backend(sim_store):
    return SimBackend(sim_store)


@pytest.fixture
def tools(backend):
    return make_read_only_tools(backend)


def inject(store, *ops):
    with store.mutate() as state:
        for op in ops:
            apply_op(state, op)


def test_tool_names(tools):
    assert set(tools) == set(READ_ONLY_NAMES) == {
        "query_prometheus", "query_loki", "get_pods", "describe_pod", "rollout_history",
        "get_trace", "find_slow_traces", "get_alerts"}


def test_outputs_are_bounded(tools, sim_store, monkeypatch):
    monkeypatch.setenv("TOOL_MAX_CHARS", "500")
    inject(sim_store, {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    out = tools["query_loki"](logql='{app="orders"}', minutes=15)
    assert len(out) <= 500 + 60 and "truncated" in out


def test_get_pods_and_describe(tools, sim_store):
    inject(sim_store, {"op": "set_image", "target": "orders", "tag": "v9.9.9"})
    pods = tools["get_pods"]()
    assert "ImagePullBackOff" in pods and "postgres-0" in pods
    stuck = next(p.name for p in observe.pods(sim_store.load()) if p.status == "ImagePullBackOff")
    desc = tools["describe_pod"](name=stuck)
    assert "Failed to pull image" in desc and "opspilot-orders:v9.9.9" in desc
    assert "not found" in tools["describe_pod"](name="nope-123")


def test_describe_never_shows_secret_values(tools, sim_store):
    name = next(p.name for p in observe.pods(sim_store.load()) if p.app == "orders")
    desc = tools["describe_pod"](name=name)
    assert "DB_PASSWORD" in desc and "secret 'db-credentials'" in desc


def test_get_pods_other_namespace_refused(tools):
    assert "not allowed" in tools["get_pods"](namespace="kube-system")


def test_rollout_history_shows_changes(tools, sim_store):
    inject(sim_store, {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    out = tools["rollout_history"](deployment="orders")
    assert "image dev -> 1.1.0" in out and "REVISION" in out


def test_prometheus_queries(tools, sim_store):
    inject(sim_store, {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    q = ('sum by (service) (rate(http_requests_total{status=~"5.."}[5m])) '
         '/ sum by (service) (rate(http_requests_total[5m]))')
    out = tools["query_prometheus"](promql=q)
    assert 'service="orders"' in out
    p95 = tools["query_prometheus"](
        promql='histogram_quantile(0.95, sum by (le, service) (rate(http_request_duration_seconds_bucket[5m])))')
    assert 'service="payments"' in p95
    assert "no data" in tools["query_prometheus"](promql="node_load1")


def test_loki_filters(tools, sim_store):
    inject(sim_store, {"op": "scale", "target": "postgres", "replicas": 0})
    out = tools["query_loki"](logql='{app="orders"} |= "database connection failed"')
    assert "Connection refused" in out
    assert "no log lines" in tools["query_loki"](logql='{app="orders"} |= "zzz-not-there"')
    assert "unsupported" in tools["query_loki"](logql="rate({app=\"orders\"}[5m])")


def test_traces(tools, sim_store):
    inject(sim_store, {"op": "set_env", "target": "payments", "env": {"PROCESSING_DELAY_MS": "3000"}})
    slow = tools["find_slow_traces"](service="gateway", min_duration_ms=1000, limit=3)
    assert "payments" in slow
    trace_id = observe.find_slow_traces(sim_store.load(), "gateway")[0].trace_id
    detail = tools["get_trace"](trace_id=trace_id)
    assert "payments POST /payments" in detail
    assert "not found" in tools["get_trace"](trace_id="0" * 32)


def test_alerts(tools, sim_store):
    assert "no firing alerts" in tools["get_alerts"]()
    inject(sim_store, {"op": "scale", "target": "postgres", "replicas": 0})
    assert "DBConnectionErrors" in tools["get_alerts"]()


def test_mcp_server_lists_all_tools(backend, approval_key):
    server = build_server(backend)

    async def names():
        return {t.name for t in await server.list_tools()}

    assert asyncio.run(names()) == set(READ_ONLY_NAMES) | {"restart", "rollback", "scale"}


def test_no_data_hint_lists_only_neutral_metric_names(tools, sim_store):
    hint = tools["query_prometheus"](promql="node_load1")
    assert "no data" in hint and "http_requests_total" in hint and "app_cache_bytes" in hint
    assert "chaos" not in hint
    out = tools["query_prometheus"](promql="app_cache_bytes")
    assert "no data" not in out and 'service="orders"' in out
    assert "no data" in tools["query_prometheus"](promql="chaos_memory_allocated_bytes")  # old name is gone


# ------------------------------------------------------------------ query_loki minutes are clamped (L9)
@pytest.mark.parametrize("minutes,shown", [(100000, "last 360m"), (0, "last 1m"), (-5, "last 1m"), ("30", "last 30m")])
def test_loki_minutes_are_clamped(tools, minutes, shown):
    assert shown in tools["query_loki"](logql='{app="orders"}', minutes=minutes)


def test_loki_minutes_must_be_a_number(tools):
    assert "minutes must be a whole number" in tools["query_loki"](logql='{app="orders"}', minutes="soon")


# ------------------------------------------------------------------ model-supplied regex on the sim (S7)
@pytest.mark.parametrize("call", [
    lambda t: t["query_prometheus"](promql='http_requests_total{service=~"' + "a" * 300 + '"}'),
    lambda t: t["query_prometheus"](promql='http_requests_total{service=~"(orders"}'),
    lambda t: t["query_loki"](logql='{app="orders"} |~ "' + "x" * 300 + '"'),
    lambda t: t["query_loki"](logql='{app="orders"} |~ "[unclosed"'),
    lambda t: t["query_loki"](logql='{app=~"ord(ers"}'),
    lambda t: t["query_loki"](logql='{app="orders"} !~ "(bad"'),
])
def test_sim_refuses_long_or_invalid_regexes_with_a_clear_line(tools, call):
    out = call(tools)
    assert out.startswith("error:") and "regex" in out and "\n" not in out.strip()


def test_sim_still_answers_normal_regexes(tools):
    assert 'service="orders"' in tools["query_prometheus"](promql='sum by (service) (rate(http_requests_total{service=~"ord.*"}[5m]))')
    assert "no log lines" not in tools["query_loki"](logql='{app=~"orders|gateway"} |~ "request"')
