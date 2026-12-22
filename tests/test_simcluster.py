"""The simulated cluster must show, for each fault class, the signals the real
stack would show (roadmap incident table)."""

import pytest

from simcluster import observe
from simcluster.ops import apply_op
from simcluster.state import baseline, spec_view


def alert_names(state, **labels):
    out = set()
    for a in observe.firing_alerts(state):
        if all(a["labels"].get(k) == v for k, v in labels.items()):
            out.add(a["labels"]["alertname"])
    return out


def pods_of(state, app):
    return [p for p in observe.pods(state) if p.app == app]


def log_text(state, app, contains=None):
    return "\n".join(line.line for line in observe.logs(state, app, contains=contains, limit=500))


def run(state, *ops):
    for op in ops:
        apply_op(state, op)
    return state


def test_baseline_is_healthy_with_no_alerts():
    state = baseline()
    assert observe.is_healthy(state)
    assert observe.firing_alerts(state) == []
    assert {p.app for p in observe.pods(state)} >= {"gateway", "orders", "payments", "postgres"}
    assert all(p.ready and p.status == "Running" for p in observe.pods(state))
    m = observe.metrics(state)
    assert m["gateway"].rps > 0
    assert m["orders"].error_ratio == 0
    assert m["payments"].p95_s < 1


def test_database_down():
    state = run(baseline(), {"op": "scale", "target": "postgres", "replicas": 0})
    assert "DBConnectionErrors" in alert_names(state, service="orders")
    assert pods_of(state, "postgres") == []
    assert "connection refused" in log_text(state, "orders").lower()
    assert not observe.is_healthy(state)


def test_bad_deploy_raises_error_rate_and_adds_revision():
    state = run(baseline(), {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    assert "HighErrorRate" in alert_names(state, service="orders")
    # downstream noise: the gateway returns 502 for every failed order
    assert "HighErrorRate" in alert_names(state, service="gateway")
    assert len(state.workloads["orders"].revisions) == 2
    assert "KeyError: 'currency'" in log_text(state, "orders")
    assert all(p.image.endswith(":1.1.0") for p in pods_of(state, "orders"))


def test_wrong_db_host_crashloops_new_pod_but_old_pod_keeps_serving():
    state = run(baseline(), {"op": "set_env", "target": "orders", "env": {"DB_HOST": "postgres-db"}})
    orders = pods_of(state, "orders")
    assert any(p.status == "CrashLoopBackOff" and p.restarts > 2 for p in orders)
    assert any(p.status == "Running" and p.ready for p in orders)
    assert "PodRestartLoop" in alert_names(state)
    assert "could not translate host name" in log_text(state, "orders")


def test_memory_leak_gets_oomkilled():
    state = run(baseline(), {"op": "set_env", "target": "orders", "env": {"CACHE_GROWTH_MB_PER_MIN": "64"}})
    assert "OOMKilled" in alert_names(state)
    pod = pods_of(state, "orders")[0]
    assert pod.last_terminated and pod.last_terminated["reason"] == "OOMKilled"
    m = observe.metrics(state)["orders"]
    assert m.memory_bytes > 0.9 * m.memory_limit_bytes


def test_cpu_saturation_under_load():
    state = run(
        baseline(),
        {"op": "set_resources", "target": "orders", "cpu_limit": "50m"},
        {"op": "start_load", "rps": 40},
    )
    m = observe.metrics(state)["orders"]
    assert m.throttle_ratio > 0.5
    assert m.p95_s > 1
    assert "HighLatencyP95" in alert_names(state, service="orders")


def test_slow_payments_shows_in_traces():
    state = run(baseline(), {"op": "set_env", "target": "payments", "env": {"PROCESSING_DELAY_MS": "3000"}})
    assert "HighLatencyP95" in alert_names(state, service="payments")
    slow = observe.find_slow_traces(state, "gateway", min_duration_ms=1000)
    assert slow
    t = slow[0]
    payments_span = max(s.duration_ms for s in t.spans if s.service == "payments")
    assert payments_span >= 0.8 * t.duration_ms
    assert observe.get_trace(state, t.trace_id) is not None


def test_bad_readiness_path_never_ready():
    state = run(baseline(), {"op": "set_readiness_path", "target": "orders", "path": "/readyz"})
    orders = pods_of(state, "orders")
    stuck = [p for p in orders if not p.ready]
    assert stuck and stuck[0].status == "Running"
    assert any("Readiness probe failed" in e for e in stuck[0].events)
    assert "PodNotReady" in alert_names(state)


@pytest.mark.parametrize("target", ["orders", "payments"])  # INC-08, INC-29
def test_deleting_the_secret_does_not_stop_running_pods(target):
    """A container reads its Secret when it is created. On the kind cluster (INC-08, 2026-12-22) every
    running pod kept serving; only the new pod of the restarted service failed."""
    state = run(baseline(), {"op": "delete_secret", "name": "db-credentials"}, {"op": "rollout_restart", "target": target})
    assert [p.ready for p in pods_of(state, "postgres")] == [True]
    for app in ("gateway", "orders", "payments"):
        assert any(p.ready for p in pods_of(state, app)), app
    assert [p.app for p in observe.pods(state) if p.status == "CreateContainerConfigError"] == [target]
    assert "ContainerConfigError" in alert_names(state)
    assert not alert_names(state) & {"DBConnectionErrors", "HighErrorRate"}


def test_rollout_history_says_when_a_workload_is_scaled_to_zero(tmp_path):
    from mcp_server.backends.sim import SimBackend
    from simcluster.state import SimStore

    store = SimStore(tmp_path / "state.json")
    store.reset()
    state = run(store.load(), {"op": "scale", "target": "postgres", "replicas": 0})
    store.save(state)
    assert "(desired replicas 0)" in SimBackend(store).rollout_history("postgres").splitlines()[0]
    assert "(desired replicas 1)" in SimBackend(store).rollout_history("orders").splitlines()[0]


def test_postgres_created_after_the_secret_is_gone_cannot_start():
    state = run(baseline(), {"op": "delete_secret", "name": "db-credentials"},
                {"op": "scale", "target": "postgres", "replicas": 1})
    assert pods_of(state, "postgres")  # it already had 1 replica: nothing is recreated
    run(state, {"op": "scale", "target": "postgres", "replicas": 0}, {"op": "scale", "target": "postgres", "replicas": 1})
    assert not pods_of(state, "postgres")
    run(state, {"op": "restore_secret", "name": "db-credentials"})
    assert pods_of(state, "postgres")


def test_missing_secret_after_restart():
    state = run(
        baseline(),
        {"op": "delete_secret", "name": "db-credentials"},
        {"op": "rollout_restart", "target": "orders"},
    )
    assert any(p.status == "CreateContainerConfigError" for p in pods_of(state, "orders"))
    assert "ContainerConfigError" in alert_names(state)


def test_missing_image_tag():
    state = run(baseline(), {"op": "set_image", "target": "orders", "tag": "v9.9.9"})
    assert any(p.status == "ImagePullBackOff" for p in pods_of(state, "orders"))
    assert "ImagePullFailure" in alert_names(state)


def test_db_connection_exhaustion():
    state = run(
        baseline(),
        {"op": "scale", "target": "orders", "replicas": 3},
        {"op": "set_env", "target": "postgres", "env": {"POSTGRES_MAX_CONNECTIONS": "7"}},
        {"op": "start_load", "rps": 30},
    )
    assert "too many clients" in log_text(state, "orders")
    assert "too many clients" in log_text(state, "postgres")
    assert "DBConnectionErrors" in alert_names(state, service="orders")
    assert "HighErrorRate" in alert_names(state, service="orders")


def test_false_alarm_fires_while_healthy():
    state = run(baseline(), {"op": "set_alert_threshold", "alert": "HighLatencyP95", "value": 0.01})
    assert "HighLatencyP95" in alert_names(state)
    assert observe.is_healthy(state)
    assert "ERROR" not in log_text(state, "orders")


def test_rollback_restores_previous_template():
    state = run(baseline(), {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    apply_op(state, {"op": "rollback", "target": "orders", "revision": 1})
    assert observe.is_healthy(state)
    assert all(p.image.endswith(":dev") for p in pods_of(state, "orders"))


def test_rollback_to_active_template_removes_stuck_pod():
    state = run(baseline(), {"op": "set_image", "target": "orders", "tag": "v9.9.9"})
    apply_op(state, {"op": "rollback", "target": "orders", "revision": 1})
    assert len(pods_of(state, "orders")) == 1
    assert observe.is_healthy(state)


def test_scale_changes_pod_count():
    state = run(baseline(), {"op": "scale", "target": "payments", "replicas": 3})
    assert len(pods_of(state, "payments")) == 3


def test_store_roundtrip_and_reset(sim_store):
    with sim_store.mutate() as state:
        apply_op(state, {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    loaded = sim_store.load()
    assert loaded.workloads["orders"].image_tag == "1.1.0"
    assert spec_view(loaded) != spec_view(baseline())
    sim_store.reset()
    assert spec_view(sim_store.load()) == spec_view(baseline())


def test_logs_filter_and_limit():
    state = run(baseline(), {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    lines = observe.logs(state, "orders", contains="KeyError", limit=5)
    assert 0 < len(lines) <= 5
    assert all("KeyError" in line.line for line in lines)


def test_two_faults_show_two_signals():
    state = run(
        baseline(),
        {"op": "set_image", "target": "orders", "tag": "1.1.0"},
        {"op": "set_env", "target": "payments", "env": {"PROCESSING_DELAY_MS": "3000"}},
    )
    assert "HighErrorRate" in alert_names(state, service="orders")
    assert "HighLatencyP95" in alert_names(state, service="payments")


def test_scaling_down_clears_connection_exhaustion():
    state = run(
        baseline(),
        {"op": "scale", "target": "orders", "replicas": 3},
        {"op": "set_env", "target": "postgres", "env": {"POSTGRES_MAX_CONNECTIONS": "7"}},
        {"op": "start_load", "rps": 30},
        {"op": "scale", "target": "orders", "replicas": 1},
    )
    assert "DBConnectionErrors" not in alert_names(state)
