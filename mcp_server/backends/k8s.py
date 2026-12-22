"""Backend for a real cluster: kubectl for Kubernetes objects, HTTP APIs for
Prometheus, Loki, Tempo and Alertmanager (port-forwarded to localhost by
`make port-forward`)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone

import httpx

from mcp_server import text
from mcp_server.backends.base import ALLOWED_TARGETS, WORKLOAD_KIND, Backend

_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")
# Hex only (what Tempo's HTTP API takes); 1-32 digits because Tempo drops leading zeros.
_TRACE_ID = re.compile(r"^[0-9a-fA-F]{1,32}$")
MAX_SLOW_TRACES = 10  # find_slow_traces fetches each returned trace once


def most_self_time(spans: list[dict]) -> tuple[dict, float] | None:
    """The span with the most self time, and that time in ms. Self time = the
    span's duration minus the part covered by its direct children (the union of
    their start/end intervals, so parallel children are not counted twice)."""
    children: dict[str, list[dict]] = {}
    for s in spans:
        if s.get("parent_id"):
            children.setdefault(s["parent_id"], []).append(s)
    best: tuple[dict, float] | None = None
    for s in spans:
        covered, cur = 0, None  # cur = (start, end) of the merged interval being built
        for c in sorted(children.get(s["span_id"], []), key=lambda c: c["start"]):
            a, b = max(c["start"], s["start"]), min(c["end"], s["end"])
            if b <= a:
                continue
            if cur is None or a > cur[1]:
                covered += (cur[1] - cur[0]) if cur else 0
                cur = (a, b)
            else:
                cur = (cur[0], max(cur[1], b))
        covered += (cur[1] - cur[0]) if cur else 0
        self_ms = s["duration_ms"] - covered / 1e6
        if best is None or self_ms > best[1]:
            best = (s, self_ms)
    return best


class K8sBackend(Backend):
    name = "k8s"

    def __init__(self, namespace: str = "opspilot", context: str | None = None, runner=subprocess.run,
                 http: httpx.Client | None = None, prometheus_url: str = "http://localhost:9090",
                 loki_url: str = "http://localhost:3100", tempo_url: str = "http://localhost:3200",
                 alertmanager_url: str = "http://localhost:9093", timeout_s: float = 10.0):
        self.namespace = namespace
        self.context = context
        self.runner = runner
        self.http = http or httpx.Client(timeout=timeout_s)
        self.prometheus_url = prometheus_url.rstrip("/")
        self.loki_url = loki_url.rstrip("/")
        self.tempo_url = tempo_url.rstrip("/")
        self.alertmanager_url = alertmanager_url.rstrip("/")
        self.timeout_s = timeout_s

    @classmethod
    def from_env(cls) -> "K8sBackend":
        env = os.environ
        # OPSPILOT_AGENT_CONTEXT: the least-privilege context of the opspilot-agent ServiceAccount
        # (make agent-context); chaos and the eval harness keep using KUBE_CONTEXT.
        context = env.get("OPSPILOT_AGENT_CONTEXT") or env.get("KUBE_CONTEXT") or None
        return cls(namespace=env.get("OPSPILOT_NAMESPACE", "opspilot"), context=context,
                   prometheus_url=env.get("PROMETHEUS_URL", "http://localhost:9090"),
                   loki_url=env.get("LOKI_URL", "http://localhost:3100"),
                   tempo_url=env.get("TEMPO_URL", "http://localhost:3200"),
                   alertmanager_url=env.get("ALERTMANAGER_URL", "http://localhost:9093"))

    # -- plumbing -----------------------------------------------------------
    def _kubectl(self, *args: str, namespace: str | None = None) -> str:
        argv = ["kubectl", "-n", namespace or self.namespace]
        if self.context:
            argv += ["--context", self.context]
        argv += list(args)
        res = self.runner(argv, capture_output=True, text=True, check=False, timeout=60)
        if res.returncode != 0:
            return f"error: {(res.stderr or res.stdout).strip()}"
        return res.stdout

    def _get(self, url: str, **params) -> dict | list:
        resp = self.http.get(url, params=params)
        resp.raise_for_status()
        return resp.json()

    # -- kubernetes ---------------------------------------------------------------
    def get_pods(self, namespace: str = "opspilot") -> str:
        if namespace not in text.ALLOWED_NAMESPACES:
            return f"namespace {namespace!r} not allowed (opspilot, observability only)"
        raw = self._kubectl("get", "pods", "-o", "json", namespace=namespace)
        if raw.startswith("error:"):
            return raw
        rows = []
        now = time.time()
        for item in json.loads(raw).get("items", []):
            statuses = item.get("status", {}).get("containerStatuses", []) or []
            ready = sum(1 for c in statuses if c.get("ready"))
            total = len(item.get("spec", {}).get("containers", [])) or len(statuses)
            status = item.get("status", {}).get("phase", "Unknown")
            for c in statuses:
                st = c.get("state", {})
                if "waiting" in st:
                    status = st["waiting"].get("reason", status)
                elif "terminated" in st:
                    status = st["terminated"].get("reason", status)
            created = item["metadata"].get("creationTimestamp")
            rows.append({
                "name": item["metadata"]["name"], "ready": f"{ready}/{total}", "status": status,
                "restarts": sum(c.get("restartCount", 0) for c in statuses),
                "age": text.age(now - text.parse_ts(created)) if created else "?",
                "image": (statuses[0].get("image") if statuses else item["spec"]["containers"][0].get("image", "?")),
            })
        return text.pods_table(rows)

    def describe_pod(self, name: str) -> str:
        if not _NAME.match(name or ""):
            return f"invalid pod name {name!r}"
        return self._kubectl("describe", "pod", name)

    def rollout_history(self, deployment: str) -> str:
        if deployment not in WORKLOAD_KIND:
            return f"{deployment!r} is not an OpsPilot workload ({', '.join(WORKLOAD_KIND)})"
        kind = WORKLOAD_KIND[deployment]
        # a StatefulSet keeps its old templates in ControllerRevisions, a Deployment in ReplicaSets
        raw = self._kubectl("get", "controllerrevisions" if kind == "statefulset" else "rs",
                            "-l", f"app={deployment}", "-o", "json")
        if raw.startswith("error:"):
            return raw
        workload_raw = self._kubectl("get", f"{kind}/{deployment}", "-o", "json")
        workload = {} if workload_raw.startswith("error:") else json.loads(workload_raw)
        now = time.time()
        revisions = []
        for item in json.loads(raw).get("items", []):
            meta = item["metadata"]
            if kind == "statefulset":
                template, number = item["data"]["spec"]["template"], item["revision"]
                st = workload.get("status", {}) if meta["name"] == workload.get("status", {}).get("updateRevision") else {}
            else:
                template, st = item["spec"]["template"], item.get("status", {})
                number = meta.get("annotations", {}).get("deployment.kubernetes.io/revision", 0)
            revisions.append({
                "revision": int(number),
                "age": text.age(now - text.parse_ts(meta["creationTimestamp"])) + " ago",
                **self._template_view(deployment, template),
                "ready": f"{st.get('readyReplicas', 0)}/{st.get('replicas', 0)}",
            })
        revisions.sort(key=lambda r: r["revision"])
        desired = workload.get("spec", {}).get("replicas")
        return text.history_table(f"{kind}/{deployment}", revisions,
                                  "" if desired is None else f"desired replicas {desired}")

    @staticmethod
    def _template_view(name: str, template: dict) -> dict:
        """The image and the parts of a pod template that rollout_history compares."""
        containers = template["spec"]["containers"]
        c = next((x for x in containers if x["name"] == name), containers[0])
        limits = c.get("resources", {}).get("limits", {})
        image = re.sub(r"(@sha256:[0-9a-f]{12})[0-9a-f]+", r"\1", c.get("image", "?"))  # as docker shortens it
        return {"image": image, "template": {
            "image": image, "env": {e["name"]: e.get("value", "<from secret>") for e in c.get("env", [])},
            "cpu_limit": limits.get("cpu"), "memory_limit": limits.get("memory"),
            "readiness_path": c.get("readinessProbe", {}).get("httpGet", {}).get("path"),
            "restarted_at": template.get("metadata", {}).get("annotations", {}).get("kubectl.kubernetes.io/restartedAt")}}

    # -- telemetry -------------------------------------------------------------
    def _http_error(self, service: str, base_url: str, exc: httpx.HTTPError) -> str:
        """One line for the model: the server's own error text on 4xx/5xx, or how
        to reach the service when the connection fails."""
        if isinstance(exc, httpx.HTTPStatusError):
            resp = exc.response
            try:
                body = resp.json()
                detail = (f"{body.get('errorType', '')}: {body.get('error', '')}".strip(": ")
                          if isinstance(body, dict) else "") or resp.text
            except ValueError:
                detail = resp.text
            detail = " ".join((detail or resp.reason_phrase or "").split())[:500]
            return f"error: {service} answered HTTP {resp.status_code}: {detail}"
        return (f"error: {service} query failed: cannot reach {base_url} ({type(exc).__name__}: {exc}); "
                "is `make port-forward` running?")

    def query_prometheus(self, promql: str) -> str:
        try:
            data = self._get(f"{self.prometheus_url}/api/v1/query", query=promql)
        except httpx.HTTPError as exc:
            return self._http_error("prometheus", self.prometheus_url, exc)
        result = data.get("data", {}) if isinstance(data, dict) else {}
        kind, raw = result.get("resultType"), result.get("result")
        if kind in ("scalar", "string") and isinstance(raw, list) and len(raw) == 2:
            shown = raw[1] if kind == "scalar" else json.dumps(raw[1])
            return f"query: {promql}\n{kind} {shown}"
        samples = []
        for r in raw if isinstance(raw, list) else []:
            value = r.get("value") or (r.get("values") or [[0, "nan"]])[-1]
            labels = {k: v for k, v in r.get("metric", {}).items() if k != "__name__"}
            try:
                samples.append((labels, float(value[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return text.vector_text(promql, samples, "range query, last value of each series" if kind == "matrix" else "")

    def query_loki(self, logql: str, minutes: int = 15) -> str:
        end = time.time_ns()
        start = end - int(minutes) * 60 * 1_000_000_000
        try:
            data = self._get(f"{self.loki_url}/loki/api/v1/query_range", query=logql, start=start, end=end,
                             limit=40, direction="backward")
        except httpx.HTTPError as exc:
            return self._http_error("loki", self.loki_url, exc)
        if data.get("data", {}).get("resultType") in ("matrix", "vector"):  # a metric query, not log lines
            samples = []
            for r in data["data"].get("result") or []:
                value = r.get("value") or (r.get("values") or [[0, "nan"]])[-1]
                try:
                    samples.append((r.get("metric", {}), float(value[1])))
                except (TypeError, ValueError, IndexError):
                    continue
            note = f"last {minutes}m" + (", last value of each series" if data["data"]["resultType"] == "matrix"
                                         else "")
            return text.vector_text(logql, samples, note)
        lines = []
        for stream in data.get("data", {}).get("result", []):
            pod = stream.get("stream", {}).get("pod", "?")
            for ts, line in stream.get("values", []):
                lines.append((int(ts), pod, line))
        if not lines:
            return f"query: {logql} (last {minutes}m)\nno log lines"
        lines.sort(reverse=True)
        out = [f"query: {logql} (last {minutes}m, newest first, {min(len(lines), 40)} lines)"]
        for ts, pod, line in lines[:40]:
            stamp = datetime.fromtimestamp(ts / 1e9, tz=timezone.utc).strftime("%H:%M:%S")
            out.append(f"{stamp} {pod} {line}")
        return "\n".join(out)

    def _trace_spans(self, trace_id: str) -> list[dict]:
        """Spans of one Tempo trace (start/end in ns), sorted by start. Raises
        httpx.HTTPError or ValueError when Tempo cannot return it."""
        data = self._get(f"{self.tempo_url}/api/traces/{trace_id}")
        batches = data.get("batches") or data.get("resourceSpans") or data.get("trace", {}).get("resourceSpans", [])
        spans = []
        for batch in batches:
            service = next((a["value"].get("stringValue") for a in batch.get("resource", {}).get("attributes", [])
                            if a.get("key") == "service.name"), "?")
            for scope in batch.get("scopeSpans", []) or batch.get("instrumentationLibrarySpans", []):
                for s in scope.get("spans", []):
                    start, end = int(s.get("startTimeUnixNano", 0)), int(s.get("endTimeUnixNano", 0))
                    code = str(s.get("status", {}).get("code", ""))
                    spans.append({"span_id": s.get("spanId"), "parent_id": s.get("parentSpanId") or None,
                                  "service": service, "name": s.get("name", "?"), "duration_ms": (end - start) / 1e6,
                                  "start": start, "end": end,
                                  "status": "ERROR" if code in ("2", "STATUS_CODE_ERROR") else "OK"})
        spans.sort(key=lambda s: s["start"])
        return spans

    def get_trace(self, trace_id: str) -> str:
        trace_id = trace_id.strip()
        if not _TRACE_ID.match(trace_id):
            return f"invalid trace id {trace_id!r}"
        try:
            spans = self._trace_spans(trace_id)
        except (httpx.HTTPError, ValueError) as exc:
            return f"trace {trace_id} not found ({exc})"
        return text.trace_text(trace_id, spans)

    def find_slow_traces(self, service: str, min_duration_ms: int = 1000, limit: int = 5) -> str:
        """Tempo search, then one get-trace call per returned trace (at most
        MAX_SLOW_TRACES) to name the span with the most self time, like the sim."""
        if service not in ALLOWED_TARGETS:
            return f"unknown service {service!r}"
        q = f'{{ resource.service.name = "{service}" && duration > {int(min_duration_ms)}ms }}'
        now = int(time.time())
        limit = max(1, min(int(limit), MAX_SLOW_TRACES))
        try:
            data = self._get(f"{self.tempo_url}/api/search", q=q, limit=limit, start=now - 3600, end=now)
        except httpx.HTTPError as exc:
            return self._http_error("tempo", self.tempo_url, exc)
        found = data.get("traces", [])[:limit]
        if not found:
            return f"no traces through {service} slower than {min_duration_ms} ms in the last hour"
        lines = [f"{len(found)} trace(s) through {service} slower than {min_duration_ms} ms:"]
        for t in found:
            trace_id = str(t.get("traceID", ""))
            head = (f"- {trace_id} {t.get('durationMs', '?')} ms root={t.get('rootServiceName')} "
                    f"{t.get('rootTraceName')}")
            try:
                spans = self._trace_spans(trace_id) if _TRACE_ID.match(trace_id) else []
            except (httpx.HTTPError, ValueError):
                spans = []
            worst = most_self_time(spans)
            if worst is None:
                lines.append(f"{head} (spans not available)")
                continue
            span, self_ms = worst
            status = "ERROR" if any(s["status"] == "ERROR" for s in spans) else "OK"
            lines.append(f"{head} status={status} most self-time: {span['service']} {span['name']} {self_ms:.0f} ms")
        return "\n".join(lines)

    def get_alerts(self) -> str:
        try:
            alerts = self._get(f"{self.alertmanager_url}/api/v2/alerts", active="true", silenced="false",
                               inhibited="false", filter=[f'namespace="{self.namespace}"', 'opspilot="true"'])
        except httpx.HTTPError as exc:
            return self._http_error("alertmanager", self.alertmanager_url, exc)
        return text.alerts_text(alerts)

    # -- actions ------------------------------------------------------------------
    def _target(self, deployment: str) -> str:
        if deployment not in WORKLOAD_KIND:
            raise ValueError(f"{deployment} is not an OpsPilot workload")
        return f"{WORKLOAD_KIND[deployment]}/{deployment}"

    def restart(self, deployment: str) -> str:
        return self._kubectl("rollout", "restart", self._target(deployment)).strip()

    def rollback(self, deployment: str, revision: int) -> str:
        target = self._target(deployment)
        if not target.startswith("deployment/"):
            return f"error: rollback is only supported for deployments, not {deployment}"
        args = ["rollout", "undo", target]
        if int(revision) > 0:
            args.append(f"--to-revision={int(revision)}")
        return self._kubectl(*args).strip()

    def scale(self, deployment: str, replicas: int) -> str:
        return self._kubectl("scale", self._target(deployment), f"--replicas={int(replicas)}").strip()
