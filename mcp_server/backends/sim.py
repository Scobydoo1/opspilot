"""Backend that answers from the simulated cluster (`simcluster/`)."""

from __future__ import annotations

from datetime import datetime, timezone

from mcp_server import text
from mcp_server.backends.base import Backend
from mcp_server.backends.sim_query import KNOWN_METRICS, QueryError, eval_logql, eval_promql
from mcp_server.system import system
from simcluster import observe
from simcluster.observe import MIN_OBSERVED_AGE_S
from simcluster.model import _suffix
from simcluster.ops import OpError, apply_op
from simcluster.state import SimState, SimStore, Workload

OBSERVABILITY_PODS = [
    ("alertmanager-kube-prometheus-stack-alertmanager-0", "2/2"),
    ("kube-prometheus-stack-grafana-6d9c7f7b8-qm2xz", "3/3"),
    ("kube-prometheus-stack-kube-state-metrics-5b8d9c6f7-p4vkt", "1/1"),
    ("kube-prometheus-stack-operator-7c9f5d8b6-w8n2j", "1/1"),
    ("loki-0", "1/1"),
    ("prometheus-kube-prometheus-stack-prometheus-0", "2/2"),
    ("promtail-h7k2d", "1/1"),
    ("tempo-0", "1/1"),
]
SECRET_ENV = {
    "orders": {"DB_PASSWORD": "orders-password"},
    "payments": {"DB_PASSWORD": "payments-password"},
    "postgres": {"POSTGRES_PASSWORD": "postgres-password", "ORDERS_PASSWORD": "orders-password",
                 "PAYMENTS_PASSWORD": "payments-password"},
}


def _view(w: Workload, template: dict) -> dict:
    return {"image": f"{w.image_repo}:{template['image_tag']}", "env": template["env"],
            "cpu_limit": template["cpu_limit"], "memory_limit": template["memory_limit"],
            "readiness_path": template["readiness_path"], "restarted_at": template["restart_gen"]}


class SimBackend(Backend):
    name = "sim"

    def __init__(self, store: SimStore | None = None):
        self.store = store or SimStore()

    def _state(self) -> SimState:
        return self.store.load()

    # -- kubernetes ---------------------------------------------------------
    def get_pods(self, namespace: str | None = None) -> str:
        namespace = namespace or system().namespace
        if refusal := text.namespace_refusal(namespace):
            return refusal
        state = self._state()
        if namespace == "observability":
            return text.pods_table([{"name": n, "ready": r, "status": "Running", "restarts": 0, "age": "2h",
                                     "image": "-"} for n, r in OBSERVABILITY_PODS])
        rows = []
        for p in observe.pods(state):
            ready = "1/1" if p.ready else "0/1"
            rows.append({"name": p.name, "ready": ready, "status": p.status, "restarts": p.restarts,
                         "age": text.age(max(p.age_s, MIN_OBSERVED_AGE_S)), "image": p.image})
        rows.append({"name": f"trafficgen-{_suffix('tg', 9)}-{_suffix('tg1', 5)}", "ready": "1/1",
                     "status": "Running", "restarts": 0, "age": "1h", "image": "curlimages/curl:8.11.1"})
        if state.load_rps:
            rows.append({"name": f"k6-load-{_suffix(str(state.load_rps), 5)}", "ready": "1/1",
                         "status": "Running", "restarts": 0, "age": "4m", "image": "grafana/k6:0.57.0"})
        return text.pods_table(sorted(rows, key=lambda r: r["name"]))

    def describe_pod(self, name: str) -> str:
        state = self._state()
        pod = next((p for p in observe.pods(state) if p.name == name), None)
        if pod is None:
            return f'Error from server (NotFound): pods "{name}" not found'
        w = state.workloads[pod.app]
        t = pod.template
        state_line = "Running" if pod.status == "Running" else f"Waiting (Reason: {pod.status})"
        lines = [
            f"Name:           {pod.name}",
            "Namespace:      opspilot",
            f"Node:           {pod.node}",
            f"Labels:         app={pod.app}, app.kubernetes.io/part-of=opspilot",
            f"Controlled By:  {'StatefulSet/postgres' if w.kind == 'StatefulSet' else 'ReplicaSet/' + pod.name.rsplit('-', 1)[0]}",
            f"Revision:       {pod.revision}",
            f"Image:          {pod.image}",
            f"State:          {state_line}",
        ]
        if pod.last_terminated:
            lt = pod.last_terminated
            lines.append(f"Last State:     Terminated (Reason: {lt['reason']}, Exit Code: {lt['exitCode']})")
        lines += [
            f"Ready:          {pod.ready}",
            f"Restart Count:  {pod.restarts}",
            f"Limits:         cpu={t['cpu_limit']} memory={t['memory_limit']}",
        ]
        if w.port:
            lines += ["Liveness:       http-get :http/health", f"Readiness:      http-get :http{t['readiness_path']}"]
        else:
            lines += ["Readiness:      exec [pg_isready -U postgres]"]
        lines.append("Environment:")
        for k, v in sorted(t["env"].items()):
            lines.append(f"  {k}: {v}")
        for k, key in SECRET_ENV.get(pod.app, {}).items():
            lines.append(f"  {k}: <set to the key '{key}' in secret 'db-credentials'>")
        lines.append("Events:")
        lines += [f"  {e}" for e in pod.events] or ["  <none>"]
        return "\n".join(lines)

    def rollout_history(self, deployment: str) -> str:
        state = self._state()
        if deployment not in state.workloads:
            return f'Error from server (NotFound): deployments.apps "{deployment}" not found'
        w = state.workloads[deployment]
        pods = observe.pods(state)
        revisions = []
        for r in sorted(w.revisions, key=lambda r: r["revision"]):
            mine = [p for p in pods if p.app == deployment and p.template == r["template"]]
            revisions.append({
                "revision": r["revision"],
                "age": text.age(max(state.clock - r.get("created", state.clock), MIN_OBSERVED_AGE_S)) + " ago",
                "image": f"{w.image_repo}:{r['template']['image_tag']}",
                "ready": f"{sum(p.ready for p in mine)}/{len(mine)}", "template": _view(w, r["template"]),
            })
        note = f"desired replicas {w.replicas}"
        if w.template() != w.active:
            note += "; rollout in progress: new pods are not becoming ready"
        return text.history_table(f"{w.kind.lower()}/{deployment}", revisions, note)

    # -- telemetry ------------------------------------------------------------
    def query_prometheus(self, promql: str) -> str:
        try:
            samples = eval_promql(self._state(), promql)
        except QueryError as exc:
            return f"error: {exc}"
        if samples is None:
            return (f"query: {promql}\nno data (series not found; the simulator knows: "
                    + ", ".join(KNOWN_METRICS) + ")")
        return text.vector_text(promql, samples)

    def query_loki(self, logql: str, minutes: int = 15) -> str:
        try:
            lines = eval_logql(self._state(), logql, minutes=int(minutes))
        except QueryError as exc:  # LogQLError included
            return f"error: {exc}"
        if not lines:
            return f"query: {logql} (last {minutes}m)\nno log lines"
        out = [f"query: {logql} (last {minutes}m, newest first, {len(lines)} lines)"]
        for ln in lines:
            stamp = datetime.fromtimestamp(ln.ts, tz=timezone.utc).strftime("%H:%M:%S")
            out.append(f"{stamp} {ln.pod} {ln.line}")
        return "\n".join(out)

    def get_trace(self, trace_id: str) -> str:
        t = observe.get_trace(self._state(), trace_id.strip())
        if t is None:
            return f"trace {trace_id} not found"
        spans = [{"span_id": s.span_id, "parent_id": s.parent_id, "service": s.service, "name": s.name,
                  "duration_ms": s.duration_ms, "status": s.status} for s in t.spans]
        return text.trace_text(t.trace_id, spans)

    def find_slow_traces(self, service: str, min_duration_ms: int = 1000, limit: int = 5) -> str:
        found = observe.find_slow_traces(self._state(), service, float(min_duration_ms), int(limit))
        if not found:
            return f"no traces through {service} slower than {min_duration_ms} ms in the last hour"
        lines = [f"{len(found)} trace(s) through {service} slower than {min_duration_ms} ms:"]
        for t in found:
            child_ms: dict[str, float] = {}
            for s in t.spans:
                if s.parent_id:
                    child_ms[s.parent_id] = child_ms.get(s.parent_id, 0.0) + s.duration_ms
            worst = max(t.spans, key=lambda s: s.duration_ms - child_ms.get(s.span_id, 0.0))
            self_ms = worst.duration_ms - child_ms.get(worst.span_id, 0.0)
            lines.append(f"- {t.trace_id} {t.duration_ms:.0f} ms root=gateway POST /orders status={t.status} "
                         f"most self-time: {worst.service} {worst.name} {self_ms:.0f} ms")
        return "\n".join(lines)

    def get_alerts(self) -> str:
        return text.alerts_text(observe.firing_alerts(self._state()))

    # -- actions --------------------------------------------------------------
    def _act(self, op: dict) -> str:
        try:
            with self.store.mutate() as state:
                return apply_op(state, op)
        except OpError as exc:
            return f"error: {exc}"

    def restart(self, deployment: str) -> str:
        return self._act({"op": "rollout_restart", "target": deployment})

    def rollback(self, deployment: str, revision: int) -> str:
        return self._act({"op": "rollback", "target": deployment, "revision": int(revision)})

    def scale(self, deployment: str, replicas: int) -> str:
        if deployment not in system().targets:
            return f"error: {deployment} is not an OpsPilot workload"
        return self._act({"op": "scale", "target": deployment, "replicas": int(replicas)})
