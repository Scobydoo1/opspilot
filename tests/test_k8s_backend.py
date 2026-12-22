import json
import subprocess

import httpx
import pytest

from mcp_server.backends.k8s import K8sBackend

PODS = {"items": [
    {"metadata": {"name": "orders-abc-1", "creationTimestamp": "2026-12-21T10:00:00Z", "labels": {"app": "orders"}},
     "spec": {"containers": [{"name": "orders", "image": "opspilot-orders:1.1.0"}]},
     "status": {"phase": "Running", "containerStatuses": [
         {"name": "orders", "ready": False, "restartCount": 5, "image": "opspilot-orders:1.1.0",
          "state": {"waiting": {"reason": "CrashLoopBackOff"}},
          "lastState": {"terminated": {"reason": "Error", "exitCode": 1}}}]}},
]}

RS = {"items": [
    {"metadata": {"name": "orders-aaa", "creationTimestamp": "2026-12-21T09:00:00Z",
                  "annotations": {"deployment.kubernetes.io/revision": "1"}},
     "spec": {"template": {"spec": {"containers": [{"name": "orders", "image": "opspilot-orders:dev",
                                                    "env": [{"name": "DB_HOST", "value": "postgres"}]}]}}},
     "status": {"replicas": 0, "readyReplicas": 0}},
    {"metadata": {"name": "orders-bbb", "creationTimestamp": "2026-12-21T10:00:00Z",
                  "annotations": {"deployment.kubernetes.io/revision": "2"}},
     "spec": {"template": {"spec": {"containers": [{"name": "orders", "image": "opspilot-orders:dev",
                                                    "env": [{"name": "DB_HOST", "value": "postgres-db"}]}]}}},
     "status": {"replicas": 1, "readyReplicas": 0}},
]}


def _pg_revision(name, number, max_connections):
    env = [{"name": "POSTGRES_PASSWORD", "valueFrom": {"secretKeyRef": {"name": "db-credentials", "key": "p"}}},
           {"name": "POSTGRES_MAX_CONNECTIONS", "value": max_connections}]
    return {"metadata": {"name": name, "creationTimestamp": "2026-12-21T10:00:00Z"}, "revision": number,
            "data": {"spec": {"template": {"spec": {"containers": [{"name": "postgres", "image": "postgres:16", "env": env}]}}}}}


PG_REVISIONS = {"items": [_pg_revision("postgres-bbb", 2, "7"), _pg_revision("postgres-aaa", 1, "100")]}
WORKLOADS = {"deployment/orders": {"spec": {"replicas": 3}, "status": {}},
             "statefulset/postgres": {"spec": {"replicas": 1}, "status": {"updateRevision": "postgres-bbb", "replicas": 1,
                                                                          "readyReplicas": 1}}}


class Runner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, input=None, capture_output=True, text=True, check=False, timeout=None):
        self.calls.append(argv)
        out = ""
        if argv[-4:] == ["get", "pods", "-o", "json"] or ("pods" in argv and "json" in argv):
            out = json.dumps(PODS)
        elif "rs" in argv:
            out = json.dumps(RS)
        elif "controllerrevisions" in argv:
            out = json.dumps(PG_REVISIONS)
        elif argv[-1] == "json" and argv[-3] in WORKLOADS:
            out = json.dumps(WORKLOADS[argv[-3]])
        elif "describe" in argv:
            out = "Name: orders-abc-1\nEnvironment:\n  DB_PASSWORD: <set to the key 'orders-password' in secret 'db-credentials'>"
        return subprocess.CompletedProcess(argv, 0, out, "")


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/api/v1/query":
        assert request.url.params["query"] == "up"
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": {"service": "orders"}, "value": [1, "0.5"]}]}})
    if path == "/loki/api/v1/query_range":
        assert request.url.params["query"] == '{app="orders"}'
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "streams", "result": [
            {"stream": {"pod": "orders-abc-1"}, "values": [["1766311200000000000", '{"msg":"database connection failed"}']]}]}})
    if path.startswith("/api/traces/"):
        return httpx.Response(200, json={"batches": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "gateway"}}]},
            "scopeSpans": [{"spans": [{"traceId": "4bf92f3577b34da6a3ce929d0e0e4736", "spanId": "s1", "name": "POST /orders",
                                        "startTimeUnixNano": "1000000000", "endTimeUnixNano": "4000000000"}]}]}]})
    if path == "/api/search":
        assert "payments" in request.url.params["q"]
        return httpx.Response(200, json={"traces": [{"traceID": "4bf92f3577b34da6a3ce929d0e0e4736", "rootServiceName": "gateway",
                                                     "rootTraceName": "POST /orders", "durationMs": 3050}]})
    if path == "/api/v2/alerts":
        assert request.url.params.get_list("filter") == ['namespace="opspilot"', 'opspilot="true"']
        return httpx.Response(200, json=[{"labels": {"alertname": "PodRestartLoop", "severity": "critical",
                                                      "namespace": "opspilot", "pod": "orders-abc-1"},
                                           "annotations": {"summary": "Pod orders-abc-1 is restarting"},
                                           "startsAt": "2026-12-21T10:05:00Z", "status": {"state": "active"}}])
    return httpx.Response(404)


@pytest.fixture
def backend():
    return K8sBackend(runner=Runner(), http=httpx.Client(transport=httpx.MockTransport(handler)),
                      prometheus_url="http://prom", loki_url="http://loki", tempo_url="http://tempo",
                      alertmanager_url="http://am", context="kind-opspilot")


def test_get_pods_formats_status(backend):
    out = backend.get_pods()
    assert "orders-abc-1" in out and "CrashLoopBackOff" in out and "0/1" in out
    argv = backend.runner.calls[-1]
    assert argv[:3] == ["kubectl", "-n", "opspilot"] and "--context" in argv


def test_describe_pod(backend):
    assert "db-credentials" in backend.describe_pod("orders-abc-1")


def test_rollout_history_of_postgres_shows_what_changed(backend):
    """`kubectl rollout history` prints bare revision numbers for a StatefulSet, so the agent could not
    see that max_connections had been lowered (INC-10 on the kind cluster)."""
    head, _, old, new = backend.rollout_history("postgres").splitlines()
    assert "current revision 2" in head and "desired replicas 1" in head
    assert old.split()[0] == "1" and "0/0" in old
    assert "env POSTGRES_MAX_CONNECTIONS 100 -> 7" in new and "1/1" in new and "postgres:16" in new


def test_rollout_history_states_the_desired_replicas(backend):
    assert "(desired replicas 3)" in backend.rollout_history("orders").splitlines()[0]


def test_rollout_history_diffs_env(backend):
    out = backend.rollout_history("orders")
    assert "DB_HOST postgres -> postgres-db" in out


def test_http_tools(backend):
    assert 'service="orders"' in backend.query_prometheus("up")
    assert "database connection failed" in backend.query_loki('{app="orders"}', minutes=15)
    assert "gateway POST /orders" in backend.get_trace("4bf92f3577b34da6a3ce929d0e0e4736")
    assert "3050" in backend.find_slow_traces("payments", 1000, 5)
    assert "PodRestartLoop" in backend.get_alerts()


def test_actions_build_kubectl(backend):
    backend.restart("orders")
    assert backend.runner.calls[-1][-3:] == ["rollout", "restart", "deployment/orders"]
    backend.rollback("orders", 1)
    assert backend.runner.calls[-1][-4:] == ["rollout", "undo", "deployment/orders", "--to-revision=1"]
    backend.scale("postgres", 1)
    assert backend.runner.calls[-1][-3:] == ["scale", "statefulset/postgres", "--replicas=1"]


def test_backend_refuses_unknown_namespace(backend):
    assert "not allowed" in backend.get_pods("kube-system")


def _span(span_id, parent, name, start_ms, end_ms, code=0):
    return {"spanId": span_id, "parentSpanId": parent, "name": name, "status": {"code": code},
            "startTimeUnixNano": str(int(start_ms * 1e6)), "endTimeUnixNano": str(int(end_ms * 1e6))}


def _batch(service, *spans):
    return {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
            "scopeSpans": [{"spans": list(spans)}]}


SLOW_ID, GONE_ID = "a" * 32, "b" * 32
# gateway -> orders -> (orders INSERT, payments -> payments INSERT); payments holds 2810 ms of its own
SLOW_TRACE = {"batches": [
    _batch("gateway", _span("g", "", "POST /orders", 0, 3000)),
    _batch("orders", _span("o", "g", "POST /orders", 100, 2950), _span("od", "o", "INSERT orders", 110, 115)),
    _batch("payments", _span("p", "o", "POST /payments", 120, 2940, code=2),
           _span("pd", "p", "INSERT payments", 130, 140)),
]}


def tempo_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/search":
        return httpx.Response(200, json={"traces": [
            {"traceID": SLOW_ID, "rootServiceName": "gateway", "rootTraceName": "POST /orders", "durationMs": 3000},
            {"traceID": GONE_ID, "rootServiceName": "gateway", "rootTraceName": "POST /orders", "durationMs": 2500}]})
    if request.url.path == f"/api/traces/{SLOW_ID}":
        return httpx.Response(200, json=SLOW_TRACE)
    return httpx.Response(404)


def test_find_slow_traces_names_span_with_most_self_time():
    b = K8sBackend(runner=Runner(), http=httpx.Client(transport=httpx.MockTransport(tempo_handler)),
                   tempo_url="http://tempo")
    out = b.find_slow_traces("payments", 1000, 5).splitlines()
    assert out[0] == "2 trace(s) through payments slower than 1000 ms:"
    # same shape as the sim backend's line
    assert out[1] == (f"- {SLOW_ID} 3000 ms root=gateway POST /orders status=ERROR "
                      "most self-time: payments POST /payments 2810 ms")
    assert out[2].startswith(f"- {GONE_ID} 2500 ms root=gateway POST /orders") and "most self-time" not in out[2]


def test_self_time_counts_overlapping_children_once():
    from mcp_server.backends.k8s import most_self_time

    spans = [{"span_id": "r", "parent_id": None, "service": "gateway", "name": "root", "start": 0, "end": 1000e6,
              "duration_ms": 1000.0},
             {"span_id": "a", "parent_id": "r", "service": "orders", "name": "a", "start": 0, "end": 600e6,
              "duration_ms": 600.0},
             {"span_id": "b", "parent_id": "r", "service": "orders", "name": "b", "start": 100e6, "end": 700e6,
              "duration_ms": 600.0}]
    span, self_ms = most_self_time(spans)
    assert span["span_id"] in ("a", "b") and self_ms == 600.0  # root keeps 1000 - 700 = 300, not 1000 - 1200
    assert most_self_time([]) is None


# ------------------------------------------------------------------ query_prometheus result shapes and errors (L4)
def _prom(handler_fn):
    return K8sBackend(runner=Runner(), http=httpx.Client(transport=httpx.MockTransport(handler_fn)),
                      prometheus_url="http://prom")


def _answer(result_type, result, status=200):
    return lambda request: httpx.Response(status, json={"status": "success",
                                                        "data": {"resultType": result_type, "result": result}})


def test_prometheus_says_when_it_cuts_the_series():
    result = [{"metric": {"pod": f"orders-{i}"}, "value": [1, str(i)]} for i in range(45)]
    out = _prom(_answer("vector", result)).query_prometheus("up")
    assert "showing 30 of 45 series" in out
    assert 'pod="orders-29"' in out and 'pod="orders-30"' not in out


def test_prometheus_does_not_mention_a_cut_when_there_is_none():
    out = _prom(_answer("vector", [{"metric": {"pod": "a"}, "value": [1, "1"]}])).query_prometheus("up")
    assert "showing" not in out and 'pod="a"' in out


def test_prometheus_scalar_and_string_results():
    out = _prom(_answer("scalar", [1766311200, "0.25"])).query_prometheus("scalar(sum(up))")
    assert "scalar 0.25" in out and "no data" not in out
    out = _prom(_answer("string", [1766311200, "hello"])).query_prometheus('"hello"')
    assert 'string "hello"' in out and "no data" not in out


def test_prometheus_matrix_uses_the_last_value_and_says_so():
    result = [{"metric": {"pod": "a"}, "values": [[1, "1"], [2, "7"]]}]
    out = _prom(_answer("matrix", result)).query_prometheus("up[5m]")
    assert 'pod="a"' in out and " 7" in out and "last value" in out


@pytest.mark.parametrize("status,error_type", [(400, "bad_data"), (422, "execution"), (503, "timeout")])
def test_prometheus_error_text_reaches_the_model(status, error_type):
    def fail(request):
        return httpx.Response(status, json={"status": "error", "errorType": error_type,
                                            "error": 'parse error at char 5: unexpected "}"'})
    out = _prom(fail).query_prometheus("sum(}")
    assert out.startswith("error: prometheus") and str(status) in out and error_type in out
    assert 'parse error at char 5: unexpected "}"' in out


def test_prometheus_error_without_json_body():
    out = _prom(lambda request: httpx.Response(502, text="Bad Gateway")).query_prometheus("up")
    assert out.startswith("error: prometheus") and "502" in out and "Bad Gateway" in out


def test_prometheus_unreachable_names_the_port_forward():
    def down(request):
        raise httpx.ConnectError("connection refused")
    out = _prom(down).query_prometheus("up")
    assert out.startswith("error: prometheus") and "http://prom" in out and "make port-forward" in out


def test_loki_error_text_reaches_the_model():
    def fail(request):
        return httpx.Response(400, text="parse error at line 1, col 7: syntax error: unexpected IDENTIFIER")
    b = K8sBackend(runner=Runner(), http=httpx.Client(transport=httpx.MockTransport(fail)), loki_url="http://loki")
    out = b.query_loki("{app=orders}")
    assert out.startswith("error: loki answered HTTP 400") and "unexpected IDENTIFIER" in out


# ------------------------------------------------------------------ Loki metric queries, trace ids (L9, S11)
def test_loki_metric_query_is_shown_as_series():
    def matrix(request):
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": [
            {"metric": {"app": "orders"}, "values": [[1766311200.0, "0.5"], [1766311260.0, "2.25"]]}]}})
    b = K8sBackend(runner=Runner(), http=httpx.Client(transport=httpx.MockTransport(matrix)), loki_url="http://loki")
    out = b.query_loki('sum by (app) (rate({app="orders"} |= "error" [5m]))')
    assert 'app="orders"' in out and "2.25" in out and "1970" not in out and "last value" in out


@pytest.mark.parametrize("trace_id", ["abc/../../api/echo+AAAAAAAAAAAA", "AAAAAAAAAAAAAAAAAAAAAA==", "4bf9.2f35"])
def test_trace_ids_are_hex_only(backend, trace_id):
    assert backend.get_trace(trace_id).startswith("invalid trace id")


def test_tempo_short_hex_ids_are_accepted(backend):
    # Tempo drops leading zeros from trace ids in search results
    assert not backend.get_trace("f92f3577b34da6a3ce929d0e0e4736").startswith("invalid")
