import json
import subprocess

import httpx
import pytest

from mcp_server.backends.k8s import K8sBackend

PODS = {"items": [
    {"metadata": {"name": "orders-abc-1", "creationTimestamp": "2026-12-21T10:00:00Z", "labels": {"app": "orders"}},
     "spec": {"containers": [{"name": "orders", "image": "opspilot-orders:buggy"}]},
     "status": {"phase": "Running", "containerStatuses": [
         {"name": "orders", "ready": False, "restartCount": 5, "image": "opspilot-orders:buggy",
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
