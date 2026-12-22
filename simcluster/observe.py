"""What the simulated cluster shows to the outside: pods, metrics, logs,
traces and firing alerts. Everything is derived from state only and is
deterministic for a given state."""

from __future__ import annotations

import hashlib
import json
import re
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone

from simcluster.model import Analysis, Pod, ServiceMetrics, analyze
from simcluster.state import APP_NAMES, DEFAULT_THRESHOLDS, NAMESPACE, SimState

LOG_WINDOW_S = 15 * 60
LOG_STEP_S = 10
MIN_OBSERVED_AGE_S = 300
TRACE_COUNT = 40

PG_IP = "10.96.45.12"


# ---------------------------------------------------------------- helpers

def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _hex(seed: str, n: int) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:n]


def _rng(state: SimState, salt: str) -> random.Random:
    return random.Random(f"{int(state.clock)}-{salt}")


def pods(state: SimState) -> list[Pod]:
    return analyze(state).pods


def metrics(state: SimState) -> dict[str, ServiceMetrics]:
    return analyze(state).metrics


# ---------------------------------------------------------------- traces

@dataclass
class Span:
    span_id: str
    parent_id: str | None
    service: str
    name: str
    start_ms: float
    duration_ms: float
    status: str = "OK"  # OK | ERROR
    attributes: dict = field(default_factory=dict)


@dataclass
class Trace:
    trace_id: str
    start: float
    duration_ms: float
    status: str
    spans: list[Span]

    @property
    def root(self) -> Span:
        return self.spans[0]


def _build_trace(state: SimState, a: Analysis, i: int) -> Trace:
    rng = _rng(state, f"trace-{i}")
    trace_id = _hex(f"{int(state.clock)}-trace-{i}", 32)
    start = state.clock - LOG_WINDOW_S + i * (LOG_WINDOW_S / TRACE_COUNT)
    jitter = lambda: 0.55 + 0.5 * rng.random()  # noqa: E731 - small local sampler
    spans: list[Span] = []
    f = a.flows

    def own_ms(svc):
        return (f[svc].own_p95_s - f[svc].latency_ms_added / 1000) * 1000 * jitter() + f[svc].latency_ms_added

    sid = lambda n: _hex(f"{trace_id}-{n}", 16)  # noqa: E731
    g_ms = own_ms("gateway")
    gateway = Span(sid("g"), None, "gateway", "POST /orders", 0.0, g_ms, attributes={"http.status_code": 201})
    spans.append(gateway)
    status = "OK"

    if rng.random() < f["gateway"].own_error:
        gateway.status, gateway.attributes["http.status_code"] = "ERROR", 500
        status = "ERROR"
    elif a.metrics["orders"].business_rps > 0:
        o_ms = own_ms("orders")
        orders = Span(sid("o"), gateway.span_id, "orders", "POST /orders", g_ms * 0.3, o_ms,
                      attributes={"http.status_code": 201})
        spans.append(orders)
        db = Span(sid("od"), orders.span_id, "orders", "INSERT orders", orders.start_ms + 1, 3 * jitter(),
                  attributes={"db.system": "postgresql"})
        o_kind = f["orders"].own_error_kind
        o_failed = o_kind != "buggy" and rng.random() < f["orders"].own_error
        if o_failed:
            orders.status, orders.attributes["http.status_code"] = "ERROR", 500
            if f["orders"].own_error_kind == "conn_exhausted":
                db.status, orders.attributes["http.status_code"] = "ERROR", 503
                spans.append(db)
        else:
            spans.append(db)
            if a.metrics["payments"].business_rps > 0:
                p_ms = own_ms("payments")
                payments = Span(sid("p"), orders.span_id, "payments", "POST /payments", db.start_ms + db.duration_ms + 1,
                                p_ms, attributes={"http.status_code": 201})
                spans.append(payments)
                spans.append(Span(sid("pd"), payments.span_id, "payments", "INSERT payments",
                                  payments.start_ms + 1, 2 * jitter(), attributes={"db.system": "postgresql"}))
                if rng.random() < f["payments"].own_error:
                    payments.status, payments.attributes["http.status_code"] = "ERROR", 500
                    orders.status, orders.attributes["http.status_code"] = "ERROR", 502
                orders.duration_ms += p_ms + db.duration_ms
            elif f["orders"].downstream_unreachable:
                orders.status, orders.attributes["http.status_code"] = "ERROR", 502
            if o_kind == "buggy" and orders.status != "ERROR":
                orders.status, orders.attributes["http.status_code"] = "ERROR", 500
                orders.attributes["exception"] = "KeyError: 'currency'"
        gateway.duration_ms += orders.duration_ms
        if orders.status == "ERROR":
            gateway.status, gateway.attributes["http.status_code"] = "ERROR", 502
    status = "ERROR" if any(s.status == "ERROR" for s in spans) else status
    return Trace(trace_id=trace_id, start=start, duration_ms=round(gateway.duration_ms, 1), status=status,
                 spans=[_round(s) for s in spans])


def _round(span: Span) -> Span:
    span.start_ms = round(span.start_ms, 1)
    span.duration_ms = round(span.duration_ms, 1)
    return span


def traces(state: SimState) -> list[Trace]:
    a = analyze(state)
    if a.metrics["gateway"].business_rps <= 0:
        return []
    return [_build_trace(state, a, i) for i in range(TRACE_COUNT)]


def get_trace(state: SimState, trace_id: str) -> Trace | None:
    for t in traces(state):
        if t.trace_id == trace_id:
            return t
    return None


def find_slow_traces(state: SimState, service: str, min_duration_ms: float = 1000, limit: int = 5) -> list[Trace]:
    def server_span(t: Trace):
        return next((s for s in t.spans if s.service == service and s.name.startswith(("POST", "GET"))), None)

    hits = [(server_span(t), t) for t in traces(state)]
    hits = [(s, t) for s, t in hits if s is not None and s.duration_ms >= min_duration_ms]
    hits.sort(key=lambda st: st[0].duration_ms, reverse=True)
    return [t for _, t in hits[:limit]]


# ---------------------------------------------------------------- logs

@dataclass
class LogLine:
    ts: float
    app: str
    pod: str
    line: str


def _json_line(ts, service, level, msg, **extra) -> str:
    rec = {"ts": _iso(ts), "level": level, "service": service, "msg": msg}
    rec.update({k: v for k, v in extra.items() if v is not None})
    return json.dumps(rec)


def _db_error(service: str, env: dict, kind: str) -> str:
    host, port = env.get("DB_HOST", "postgres"), env.get("DB_PORT", "5432")
    if kind == "exhausted":
        if service == "payments":
            return "PSQLException: FATAL: sorry, too many clients already"
        return "OperationalError: connection failed: FATAL:  sorry, too many clients already"
    if host != "postgres":
        if service == "payments":
            return f"UnknownHostException: {host}: Name or service not known"
        return f'OperationalError: [Errno -2] could not translate host name "{host}" to address: Name or service not known'
    if service == "payments":
        return (f"PSQLException: Connection to {host}:{port} refused. Check that the hostname and port are correct "
                "and that the postmaster is accepting TCP/IP connections.")
    return (f'OperationalError: connection to server at "{host}" ({PG_IP}), port {port} failed: Connection refused. '
            "Is the server running on that host and accepting TCP/IP connections?")


_OWN_ERRORS = {
    ("buggy", "gateway"): ("unhandled exception", "KeyError: 'currency'"),
    ("buggy", "orders"): ("unhandled exception", "KeyError: 'currency'"),
    ("buggy", "payments"): ("unhandled exception",
                            'NullPointerException: Cannot invoke "String.toUpperCase()" because "currency" is null'),
    ("chaos_error", "gateway"): ("internal error", "RuntimeError: upstream processing failed"),
    ("chaos_error", "orders"): ("internal error", "RuntimeError: upstream processing failed"),
    ("chaos_error", "payments"): ("internal error", "PaymentProcessorException: payment processor failed"),
}
_DOWNSTREAM = {"gateway": "orders", "orders": "payments"}


def _app_pod_lines(state: SimState, a: Analysis, pod: Pod) -> list[LogLine]:
    svc = pod.app
    env = pod.template["env"]
    rng = _rng(state, f"log-{pod.name}")
    out: list[LogLine] = []
    flow, m = a.flows[svc], a.metrics[svc]
    # alerts need their `for:` duration, so the agent looks a few minutes after a change
    start = state.clock - min(LOG_WINDOW_S, max(pod.age_s, MIN_OBSERVED_AGE_S))

    def add(ts, level, msg, **extra):
        out.append(LogLine(ts, svc, pod.name, _json_line(ts, svc, level, msg, **extra)))

    def access(ts, method, path, status, ms, rid=None):
        add(ts, "INFO" if status < 500 else "ERROR", "request", request_id=rid, method=method, path=path,
            status=status, duration_ms=round(ms, 1))

    # pods that never start produce no logs
    if pod.problem in ("image", "secret"):
        return out
    if pod.problem == "db":
        err = _db_error(svc, env, "down")
        for k in range(min(pod.restarts + 1, 6)):
            t = state.clock - 25 * (k + 1)
            add(t - 21, "INFO", "service starting", version=env.get("APP_VERSION"))
            add(t - 1, "ERROR", "database connection failed", error=err)
            add(t, "ERROR", "startup failed: database unreachable after 20s")
        return out
    if pod.problem == "oom":
        for k in range(pod.restarts):
            add(state.clock - 90 - 150 * k, "INFO", "service starting", version=env.get("APP_VERSION"))

    t = start
    business_per_pod = m.business_rps / max(1, m.ready_pods)
    while t < state.clock:
        t += LOG_STEP_S * (0.6 + 0.8 * rng.random())
        if t >= state.clock:
            break
        rid = _hex(f"{pod.name}-{t}", 32)
        if pod.problem == "probe":
            access(t, "GET", pod.template["readiness_path"], 404, 1.2)
            continue
        if not pod.ready:
            # readiness probe failures dominate when no traffic arrives
            if svc in ("orders", "payments"):
                kind = "down"
                add(t - 0.01, "ERROR", "database connection failed", error=_db_error(svc, env, kind))
            else:
                add(t - 0.01, "ERROR", "readiness check failed",
                    error="ConnectError: [Errno 111] Connection refused (orders:8001)")
            access(t, "GET", "/ready", 503, 3.0)
            continue
        if business_per_pod <= 0:
            continue
        path = "/orders" if svc != "payments" else "/payments"
        ms = flow.own_p95_s * 1000 * (0.5 + 0.5 * rng.random())
        r = rng.random()
        if r < flow.own_error:
            kind = flow.own_error_kind
            if kind == "conn_exhausted":
                add(t, "ERROR", "database connection failed", request_id=rid, error=_db_error(svc, env, "exhausted"))
                access(t, "POST", path, 503, ms, rid)
            else:
                msg, err = _OWN_ERRORS[(kind, svc)]
                add(t, "ERROR", msg, request_id=rid, error=err)
                access(t, "POST", path, 500, ms, rid)
        elif svc in _DOWNSTREAM and rng.random() < flow.downstream_error:
            child = _DOWNSTREAM[svc]
            if flow.downstream_unreachable:
                err = "ConnectError: All connection attempts failed"
            else:
                code = 503 if a.flows[child].own_error_kind == "conn_exhausted" else (
                    500 if child == "payments" or a.flows[child].own_error > 0 else 502)
                err = f"HTTPStatusError: {child} returned {code}"
            add(t, "ERROR", "downstream call failed", request_id=rid, error=err)
            access(t, "POST", path, 502, ms, rid)
        else:
            if svc in _DOWNSTREAM:
                ms += a.metrics[_DOWNSTREAM[svc]].p95_s * 1000 * (0.5 + 0.5 * rng.random())
            access(t, "POST", path, 201, ms, rid)
    return out


def _pg_lines(state: SimState, a: Analysis, pod: Pod) -> list[LogLine]:
    rng = _rng(state, f"log-{pod.name}")
    out = []

    def add(ts, sev, msg):
        stamp = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        out.append(LogLine(ts, "postgres", pod.name, f"{stamp} UTC [{rng.randint(80, 9000)}] {sev}:  {msg}"))

    begin = state.clock - min(LOG_WINDOW_S, max(pod.age_s, MIN_OBSERVED_AGE_S))
    if pod.age_s < LOG_WINDOW_S:
        add(begin, "LOG", "database system is ready to accept connections")
    t = begin
    while t < state.clock:
        t += 300
        if t < state.clock:
            add(t, "LOG", "checkpoint starting: time")
    if a.conn_exhaustion > 0:
        t = state.clock - LOG_WINDOW_S
        while t < state.clock:
            t += LOG_STEP_S * (0.5 + rng.random())
            if t >= state.clock:
                break
            if rng.random() < 0.3:
                add(t, "FATAL", "remaining connection slots are reserved for roles with the SUPERUSER attribute")
            else:
                add(t, "FATAL", "sorry, too many clients already")
    return out


def logs(state: SimState, app: str, contains: str | list[str] | None = None, limit: int = 50,
         since_s: float = LOG_WINDOW_S, regex: str | None = None, excludes: list[str] | None = None) -> list[LogLine]:
    """Loki-like query `{app="<app>"} |= "<contains>"`, newest first."""
    import re

    a = analyze(state)
    lines: list[LogLine] = []
    for pod in a.pods:
        if pod.app != app:
            continue
        lines.extend(_pg_lines(state, a, pod) if app == "postgres" else _app_pod_lines(state, a, pod))
    needles = [contains] if isinstance(contains, str) else list(contains or [])
    lines = [ln for ln in lines if ln.ts >= state.clock - since_s and all(n in ln.line for n in needles)]
    if excludes:
        lines = [ln for ln in lines if not any(x in ln.line for x in excludes)]
    if regex:
        pattern = re.compile(regex)
        lines = [ln for ln in lines if pattern.search(ln.line)]
    lines.sort(key=lambda ln: ln.ts, reverse=True)
    return lines[:limit]


# ---------------------------------------------------------------- alerts

# Same severity and text as the PrometheusRule in deploy/helm/opspilot (a config
# test compares them). Texts are Prometheus templates; {threshold} is the alert's
# threshold, which the chart fills in from values and chaos rewrites.
_SEVERITY = {
    "HighErrorRate": "critical", "HighLatencyP95": "warning", "PodRestartLoop": "critical",
    "DBConnectionErrors": "critical", "PodNotReady": "warning", "ImagePullFailure": "critical",
    "ContainerConfigError": "critical", "OOMKilled": "critical",
}
_VALUE = '{{ $value | printf "%.2f" }}'
ALERT_TEXT = {  # alert -> (summary, description)
    "HighErrorRate": ("High 5xx ratio on {{ $labels.service }}",
                      f"5xx ratio on {{{{ $labels.service }}}} is {_VALUE} (threshold {{threshold}})"),
    "HighLatencyP95": ("High p95 latency on {{ $labels.service }}",
                       f"p95 latency on {{{{ $labels.service }}}} is {_VALUE}s (threshold {{threshold}}s)"),
    "PodRestartLoop": ("Pod {{ $labels.pod }} is restarting repeatedly",
                       "Container {{ $labels.container }} in pod {{ $labels.pod }} restarted more than twice in 10m "
                       "or is in CrashLoopBackOff."),
    "DBConnectionErrors": ("{{ $labels.service }} cannot connect to the database",
                           f"{{{{ $labels.service }}}} reports {_VALUE} database connection errors per second."),
    "PodNotReady": ("Pod {{ $labels.pod }} is not ready",
                    "Pod {{ $labels.pod }} has been not ready for 3 minutes."),
    "ImagePullFailure": ("Pod {{ $labels.pod }} cannot pull its image",
                         "Container {{ $labels.container }} in pod {{ $labels.pod }} is in {{ $labels.reason }}."),
    "ContainerConfigError": ("Pod {{ $labels.pod }} has a container config error",
                             "Container {{ $labels.container }} in pod {{ $labels.pod }} is in "
                             "CreateContainerConfigError."),
    "OOMKilled": ("Container {{ $labels.container }} in pod {{ $labels.pod }} was OOMKilled",
                  "The last termination of container {{ $labels.container }} in pod {{ $labels.pod }} was OOMKilled."),
}
_LABEL_REF = re.compile(r"\{\{ \$labels\.(\w+) \}\}")


def render_alert_text(template: str, labels: dict, value: float | None = None, threshold: float | None = None) -> str:
    """What Prometheus would put in the annotation, for the templates in ALERT_TEXT."""
    out = _LABEL_REF.sub(lambda m: str(labels.get(m.group(1), "")), template)
    if value is not None:
        out = out.replace(_VALUE, f"{value:.2f}")
    if threshold is not None:
        out = out.replace("{threshold}", f"{threshold:g}")
    return out


def _alert(state: SimState, name: str, value: float | None = None, threshold: float | None = None,
           **labels) -> dict:
    labels = {"alertname": name, "severity": _SEVERITY[name], "namespace": NAMESPACE, "opspilot": "true", **labels}
    fp = _hex(json.dumps(labels, sort_keys=True), 16)
    summary, description = (render_alert_text(t, labels, value, threshold) for t in ALERT_TEXT[name])
    return {
        "labels": labels,
        "annotations": {"summary": summary, "description": description},
        "startsAt": _iso(state.clock - 120),
        "endsAt": "0001-01-01T00:00:00Z",
        "status": {"state": "active", "silencedBy": [], "inhibitedBy": []},
        "fingerprint": fp,
        "generatorURL": "http://kube-prometheus-stack-prometheus.observability:9090/graph",
    }


def firing_alerts(state: SimState) -> list[dict]:
    a = analyze(state)
    out = []
    err_thr = state.threshold("HighErrorRate")
    lat_thr = state.threshold("HighLatencyP95")
    for svc in APP_NAMES:
        m = a.metrics[svc]
        if m.rps > 0 and m.error_ratio > err_thr:
            out.append(_alert(state, "HighErrorRate", m.error_ratio, err_thr, service=svc))
        if m.business_rps > 0 and m.p95_s > lat_thr:
            out.append(_alert(state, "HighLatencyP95", m.p95_s, lat_thr, service=svc))
        if m.db_errors_per_s > 0:
            out.append(_alert(state, "DBConnectionErrors", m.db_errors_per_s, service=svc))
    for p in a.pods:
        lab = {"pod": p.name, "container": p.app}
        if p.status == "CrashLoopBackOff" or p.restarts > 2:
            out.append(_alert(state, "PodRestartLoop", **lab))
        if not p.ready:
            out.append(_alert(state, "PodNotReady", **lab))
        if p.status == "ImagePullBackOff":
            out.append(_alert(state, "ImagePullFailure", reason="ImagePullBackOff", **lab))
        if p.status == "CreateContainerConfigError":
            out.append(_alert(state, "ContainerConfigError", reason="CreateContainerConfigError", **lab))
        if p.last_terminated and p.last_terminated.get("reason") == "OOMKilled":
            out.append(_alert(state, "OOMKilled", **lab))
    return out


def webhook_payload(state: SimState, alertnames: list[str] | None = None) -> dict:
    """Alertmanager webhook (v4) payload for the currently firing alerts."""
    alerts = [a for a in firing_alerts(state) if not alertnames or a["labels"]["alertname"] in alertnames]
    common = {}
    if alerts:
        common = {k: v for k, v in alerts[0]["labels"].items() if all(a["labels"].get(k) == v for a in alerts)}
    group = {"namespace": NAMESPACE}
    return {
        "version": "4",
        "groupKey": "{}/{namespace=\"opspilot\"}:{namespace=\"opspilot\"}" + f"-{_hex(str(sorted(a['fingerprint'] for a in alerts)), 8)}",
        "truncatedAlerts": 0,
        "status": "firing" if alerts else "resolved",
        "receiver": "opspilot-agent",
        "groupLabels": group,
        "commonLabels": common,
        "commonAnnotations": {},
        "externalURL": "http://kube-prometheus-stack-alertmanager.observability:9093",
        "alerts": [
            {"status": "firing", "labels": a["labels"], "annotations": a["annotations"], "startsAt": a["startsAt"],
             "endsAt": a["endsAt"], "generatorURL": a["generatorURL"], "fingerprint": a["fingerprint"]}
            for a in alerts
        ],
    }


# ---------------------------------------------------------------- health

def is_healthy(state: SimState) -> bool:
    """True when the system works (alerts may still fire, e.g. a mis-tuned rule)."""
    a = analyze(state)
    for name, w in state.workloads.items():
        if w.replicas < 1 or w.template() != w.active:
            return False
    if any(not p.ready or p.status != "Running" or p.restarts for p in a.pods):
        return False
    for svc in APP_NAMES:
        m = a.metrics[svc]
        if (m.error_ratio > 0.01 or m.p95_s > DEFAULT_THRESHOLDS["HighLatencyP95"]
                or m.db_errors_per_s > 0 or m.throttle_ratio > 0.5):
            return False
    return True
