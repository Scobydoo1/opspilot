"""Tiny PromQL / LogQL interpreters for the simulator.

They recognise the metric names and selectors the real stack exposes and
answer from the simulated state. Anything else returns no data, with a hint
listing what the simulator knows. This is a demo/test harness, not a query
engine.
"""

from __future__ import annotations

import json
import re

from simcluster import observe
from simcluster.model import BASE_MEMORY_MB, analyze
from simcluster.state import APP_NAMES, SimState

# Listed in the "no data" hint shown to the model. Every name here is one the
# real stack exports; none of them names an injected fault.
KNOWN_METRICS = (
    "http_requests_total", "http_request_duration_seconds_bucket", "db_connection_errors_total", "app_cache_bytes",
    "kube_pod_container_status_restarts_total", "kube_pod_status_ready",
    "kube_pod_container_status_waiting_reason", "kube_pod_container_status_last_terminated_reason",
    "container_cpu_usage_seconds_total", "container_cpu_cfs_throttled_periods_total",
    "container_memory_working_set_bytes", "kube_pod_container_resource_limits",
    "kube_deployment_status_replicas_available", "kube_deployment_spec_replicas", "up",
)

_MATCHER = re.compile(r'(\w+)\s*(=~|!~|!=|=)\s*"([^"]*)"')
MAX_REGEX_CHARS = 200  # model-supplied regexes run in this process: keep them short


class QueryError(ValueError):
    """A query the simulator refuses; the message is shown to the model as "error: ..."."""


def _rx(pattern: str) -> re.Pattern:
    """Compile a regex from the model's query, refusing long or invalid ones."""
    if len(pattern) > MAX_REGEX_CHARS:
        raise QueryError(f"regex longer than {MAX_REGEX_CHARS} characters; use a shorter regex")
    try:
        return _compiled(pattern)
    except re.error as exc:
        raise QueryError(f"invalid regex {pattern!r}: {exc}") from None


_CACHE: dict[str, re.Pattern] = {}


def _compiled(pattern: str) -> re.Pattern:
    if pattern not in _CACHE:
        if len(_CACHE) > 256:
            _CACHE.clear()
        _CACHE[pattern] = re.compile(pattern)
    return _CACHE[pattern]


def _matchers(query: str) -> list[tuple[str, str, str]]:
    return [(k, op, v) for k, op, v in _MATCHER.findall(query) if k not in ("le", "namespace", "job", "endpoint")]


def _keep(labels: dict, matchers) -> bool:
    for key, op, val in matchers:
        if key == "status" or key == "reason" or key == "condition" or key == "resource":
            continue  # handled by the caller
        actual = labels.get(key)
        if actual is None and key in ("service", "app", "container", "deployment"):
            actual = labels.get("service") or labels.get("container") or labels.get("deployment")
        if key == "app":
            key = "service"
        if actual is None:
            continue
        ok = {"=": actual == val, "!=": actual != val,
              "=~": op == "=~" and _rx(val).fullmatch(actual) is not None,
              "!~": op == "!~" and _rx(val).fullmatch(actual) is None}[op]
        if not ok:
            return False
    return True


def _aggregate(query: str, samples: list[tuple[dict, float]], ratio: bool) -> list[tuple[dict, float]]:
    q = query.replace(" ", "")
    by = re.search(r"(?:sum|avg|max|min)by\(([^)]*)\)", q) or re.search(r"\)by\(([^)]*)\)", q)
    if not re.match(r"^(sum|avg|max|min|count)\b", query.strip()) or not samples:
        return samples
    keys = [k.strip() for k in by.group(1).split(",")] if by else []
    groups: dict[tuple, list[float]] = {}
    for labels, value in samples:
        groups.setdefault(tuple((k, labels.get(k, "")) for k in keys), []).append(value)
    fn = max if ratio or query.strip().startswith("max") else sum
    return [(dict(k), fn(v)) for k, v in groups.items()]


def eval_promql(state: SimState, query: str) -> list[tuple[dict, float]] | None:
    a = analyze(state)
    m = a.metrics
    q = query
    matchers = _matchers(q)
    pods = [p for p in a.pods]
    out: list[tuple[dict, float]] = []
    ratio = False

    if "http_request_duration_seconds" in q:
        quant = re.search(r"histogram_quantile\(\s*([0-9.]+)", q)
        scale = 1.0
        if quant:
            qv = float(quant.group(1))
            scale = 1.15 if qv >= 0.99 else (1.0 if qv >= 0.9 else 0.55)
        elif "_sum" in q and "_count" in q:
            scale = 0.6
        elif "_count" in q:
            out = [({"service": s}, m[s].rps) for s in APP_NAMES]
            return _aggregate(q, [x for x in out if _keep(x[0], matchers)], False)
        ratio = True
        out = [({"service": s}, m[s].p95_s * scale) for s in APP_NAMES if m[s].business_rps > 0]
    elif "http_requests_total" in q:
        fivexx = re.search(r'status\s*(=~|=)\s*"5', q) is not None
        counter = "rate(" in q or "irate(" in q or "increase(" in q
        if fivexx and "/" in q:
            ratio = True
            out = [({"service": s}, m[s].error_ratio) for s in APP_NAMES if m[s].rps > 0]
        elif fivexx:
            out = [({"service": s}, m[s].rps * m[s].error_ratio) for s in APP_NAMES]
        elif re.search(r"by\s*\([^)]*status", q):
            for s in APP_NAMES:
                f = a.flows[s]
                err = m[s].rps * m[s].error_ratio
                ok = m[s].rps - err
                if ok > 0:
                    out.append(({"service": s, "status": "201" if m[s].business_rps else "200"}, ok))
                if err > 0:
                    code = "503" if f.own_error_kind == "conn_exhausted" or not m[s].ready_pods else (
                        "500" if f.own_error >= f.downstream_error else "502")
                    out.append(({"service": s, "status": code}, err))
        else:
            out = [({"service": s}, m[s].rps) for s in APP_NAMES]
        if not counter:
            out = [(lab, v * 3600) for lab, v in out]
    elif "db_connection_errors_total" in q:
        out = [({"service": s}, m[s].db_errors_per_s) for s in ("orders", "payments")]
    elif "app_cache_bytes" in q:
        out = [({"service": s}, max(0, m[s].memory_bytes - BASE_MEMORY_MB(s)) if m[s].memory_bytes > 0.9 *
                m[s].memory_limit_bytes else 0) for s in APP_NAMES]
    elif "kube_pod_container_status_restarts_total" in q:
        out = [({"pod": p.name, "container": p.app}, p.restarts) for p in pods]
    elif "kube_pod_status_ready" in q:
        want = (re.search(r'condition\s*=\s*"(\w+)"', q) or [None, "true"])[1]
        for p in pods:
            val = 1 if (p.ready and want == "true") or (not p.ready and want == "false") else 0
            out.append(({"pod": p.name, "condition": want}, val))
        if "== 1" in q.replace("==1", "== 1"):
            out = [x for x in out if x[1] == 1]
    elif "kube_pod_container_status_waiting_reason" in q:
        reason = re.search(r'reason\s*(=~|=)\s*"([^"]+)"', q)
        for p in pods:
            if p.status in ("CrashLoopBackOff", "ImagePullBackOff", "CreateContainerConfigError"):
                if reason is None or _rx(reason.group(2)).fullmatch(p.status):
                    out.append(({"pod": p.name, "container": p.app, "reason": p.status}, 1))
    elif "kube_pod_container_status_last_terminated_reason" in q:
        for p in pods:
            if p.last_terminated:
                out.append(({"pod": p.name, "container": p.app, "reason": p.last_terminated["reason"]}, 1))
    elif "container_cpu_cfs_throttled" in q:
        ratio = "/" in q
        for p in pods:
            if p.app in m and p.template == state.workloads[p.app].active:
                t = m[p.app].throttle_ratio
                out.append(({"pod": p.name, "container": p.app}, t if ratio else t * 10))
    elif "container_cpu_usage_seconds_total" in q:
        for p in pods:
            if p.template == state.workloads[p.app].active and p.ready:
                share = m[p.app].cpu_cores if p.app == "postgres" else m[p.app].cpu_cores
                out.append(({"pod": p.name, "container": p.app}, share))
    elif "container_memory_working_set_bytes" in q:
        out = [({"pod": p.name, "container": p.app}, m[p.app].memory_bytes) for p in pods
               if p.template == state.workloads[p.app].active]
    elif "kube_pod_container_resource_limits" in q:
        res = (re.search(r'resource\s*=\s*"(\w+)"', q) or [None, "cpu"])[1]
        for p in pods:
            val = m[p.app].cpu_limit_cores if res == "cpu" else m[p.app].memory_limit_bytes
            out.append(({"pod": p.name, "container": p.app, "resource": res}, val))
    elif "kube_deployment_status_replicas_available" in q:
        out = [({"deployment": s}, m[s].ready_pods) for s in APP_NAMES]
    elif "kube_deployment_spec_replicas" in q:
        out = [({"deployment": s}, state.workloads[s].replicas) for s in APP_NAMES]
    elif re.search(r"\bup\b", q):
        running = {s: any(p.app == s and p.status == "Running" for p in pods) for s in APP_NAMES}
        out = [({"service": s}, 1 if running[s] else 0) for s in APP_NAMES]
    else:
        return None
    out = [x for x in out if _keep(x[0], matchers)]
    return _aggregate(q, out, ratio)


# ---------------------------------------------------------------- LogQL

_SELECTOR = re.compile(r"^\s*\{([^}]*)\}(.*)$", re.S)
_STAGE = re.compile(r'(\|=|!=|\|~|!~)\s*"((?:[^"\\]|\\.)*)"|\|\s*json|\|\s*(\w+)\s*(=~|=|!=)\s*"([^"]*)"')


class LogQLError(QueryError):
    pass


def eval_logql(state: SimState, query: str, minutes: int = 15, limit: int = 40) -> list[observe.LogLine]:
    if re.match(r"^\s*(rate|count_over_time|sum|bytes_rate|topk)\b", query):
        raise LogQLError("unsupported in the simulator: metric queries; use a log query like {app=\"orders\"} |= \"error\"")
    sel = _SELECTOR.match(query)
    if not sel:
        raise LogQLError("expected a stream selector like {app=\"orders\"}")
    apps = set(APP_NAMES) | {"postgres"}
    pod_filter = None
    for key, op, val in _MATCHER.findall(sel.group(1)):
        if key in ("app", "container", "service"):
            apps = {x for x in apps if (x == val if op == "=" else _rx(val).fullmatch(x) if op == "=~"
                                        else x != val if op == "!=" else not _rx(val).fullmatch(x))}
        elif key == "pod":
            pod_filter = (op, val)
        elif key == "namespace" and val != "opspilot":
            return []
    contains, excludes, regexes, neg_regexes, field_filters = [], [], [], [], []
    for m in _STAGE.finditer(sel.group(2)):
        if m.group(1):
            text = m.group(2).encode().decode("unicode_escape")
            {"|=": contains, "!=": excludes, "|~": regexes, "!~": neg_regexes}[m.group(1)].append(text)
        elif m.group(3):
            field_filters.append((m.group(3), m.group(4), m.group(5)))
    for pattern in regexes + neg_regexes:
        _rx(pattern)  # refuse long or invalid ones before any matching
    if regexes:
        _rx("|".join(regexes))
    lines: list[observe.LogLine] = []
    for app in sorted(apps):
        lines += observe.logs(state, app, contains=contains, limit=1000, since_s=minutes * 60,
                              excludes=excludes, regex="|".join(regexes) if regexes else None)
    for pattern in neg_regexes:
        lines = [ln for ln in lines if not _rx(pattern).search(ln.line)]
    if pod_filter:
        op, val = pod_filter
        ops = {"=": lambda n: n == val, "!=": lambda n: n != val,
               "=~": lambda n: _rx(val).fullmatch(n) is not None, "!~": lambda n: _rx(val).fullmatch(n) is None}
        lines = [ln for ln in lines if ops[op](ln.pod)]
    for key, op, val in field_filters:
        kept = []
        for ln in lines:
            try:
                rec = json.loads(ln.line)
            except ValueError:
                continue
            actual = str(rec.get(key, ""))
            if (op == "=" and actual == val) or (op == "!=" and actual != val) or (op == "=~" and _rx(val).fullmatch(actual)):
                kept.append(ln)
        lines = kept
    lines.sort(key=lambda ln: ln.ts, reverse=True)
    return lines[:limit]
