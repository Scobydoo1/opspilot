"""Derives pods and per-service metrics from the simulated cluster state.

The numbers follow simple, documented rules (traffic flow gateway → orders →
payments → postgres, a CPU saturation curve, a connection-pool demand model),
so every chaos op produces the same kind of signal the real stack shows.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field

from simcluster.ops import DB_CLIENTS, _cpu, db_target_ok, db_up, start_problem
from simcluster.state import APP_NAMES, BUGGY_IMAGE_TAG, SimState, Workload

TRAFFICGEN_RPS = 2.0
LIVENESS_RPS = 0.1  # per pod, period 10 s
READINESS_RPS = 0.2  # per pod, period 5 s
RESERVED_PG_CONNECTIONS = 3  # superuser_reserved_connections
NODE = "opspilot-control-plane"

BASE_P95_S = {"gateway": 0.045, "orders": 0.035, "payments": 0.012}
CPU_PER_REQUEST = {"gateway": 0.004, "orders": 0.008, "payments": 0.006}
IDLE_CPU = {"gateway": 0.004, "orders": 0.005, "payments": 0.02, "postgres": 0.01}
BASE_MEMORY_MI = {"gateway": 92, "orders": 118, "payments": 310, "postgres": 160}
OOM_RESTARTS = 4
CRASH_RESTARTS = 5

_ALPHABET = "bcdfghjklmnpqrstvwxz2456789"


def _mem_bytes(value: str) -> int:
    units = {"Ki": 1024, "Mi": 1024**2, "Gi": 1024**3}
    for suffix, mult in units.items():
        if value.endswith(suffix):
            return int(float(value[: -len(suffix)]) * mult)
    return int(value)


def _suffix(seed: str, length: int) -> str:
    digest = hashlib.sha1(seed.encode()).digest()
    return "".join(_ALPHABET[b % len(_ALPHABET)] for b in digest[:length])


def pod_name(w: Workload, template: dict, index: int) -> str:
    if w.kind == "StatefulSet":
        return f"{w.name}-{index}"
    rs = _suffix(repr(sorted(template.items())) + w.name, 9)
    return f"{w.name}-{rs}-{_suffix(f'{rs}-{index}', 5)}"


@dataclass
class Pod:
    name: str
    app: str
    kind: str
    revision: int
    image: str
    status: str
    ready: bool
    restarts: int
    age_s: int
    template: dict
    last_terminated: dict | None = None
    events: list[str] = field(default_factory=list)
    problem: str | None = None  # why the pod is unhealthy (internal, never shown to the agent)
    node: str = NODE


@dataclass
class ServiceMetrics:
    service: str
    rps: float = 0.0  # all requests incl. probes
    business_rps: float = 0.0
    error_ratio: float = 0.0  # 5xx / all requests
    p95_s: float = 0.0
    db_errors_per_s: float = 0.0
    cpu_cores: float = 0.0
    cpu_limit_cores: float = 0.0
    throttle_ratio: float = 0.0
    memory_bytes: int = 0
    memory_limit_bytes: int = 0
    restarts: int = 0
    ready_pods: int = 0
    desired_pods: int = 0


@dataclass
class ServiceFlow:
    """Per-service facts the log/trace generators need."""

    own_error: float = 0.0  # failure caused inside this service
    own_error_kind: str | None = None  # buggy | chaos_error | db | conn_exhausted
    downstream_error: float = 0.0  # failures coming from the next hop
    downstream_unreachable: bool = False
    latency_ms_added: float = 0.0
    cpu_factor: float = 1.0
    own_p95_s: float = 0.0


@dataclass
class Analysis:
    pods: list[Pod]
    metrics: dict[str, ServiceMetrics]
    flows: dict[str, ServiceFlow]
    conn_exhaustion: float
    db_up: bool


def _env_float(env: dict, key: str) -> float:
    try:
        return float(env.get(key, 0) or 0)
    except ValueError:
        return 0.0


def is_buggy(template: dict) -> bool:
    return template["image_tag"] == BUGGY_IMAGE_TAG or template["env"].get("APP_VARIANT") == "buggy"


def leaks(template: dict) -> bool:
    return _env_float(template["env"], "CACHE_GROWTH_MB_PER_MIN") > 0


def _revision_of(w: Workload, template: dict) -> int:
    for r in w.revisions:
        if r["template"] == template:
            return r["revision"]
    return max((r["revision"] for r in w.revisions), default=1)


def _stuck_pod(state: SimState, w: Workload, desired: dict, problem: str) -> Pod:
    image = f"{w.image_repo}:{desired['image_tag']}"
    name = pod_name(w, desired, 0)
    age = max(30, int(state.clock - w.changed_at)) if w.changed_at else 120
    common = dict(name=name, app=w.name, kind=w.kind, revision=_revision_of(w, desired),
                  image=image, age_s=age, template=desired, problem=problem)
    if problem == "image":
        return Pod(status="ImagePullBackOff", ready=False, restarts=0, events=[
            f'Normal   Pulling  kubelet  Pulling image "{image}"',
            f'Warning  Failed   kubelet  Failed to pull image "{image}": rpc error: code = NotFound '
            f'desc = failed to pull and unpack image "docker.io/library/{image}": not found',
            "Warning  Failed   kubelet  Error: ErrImagePull",
            f'Normal   BackOff  kubelet  Back-off pulling image "{image}"',
            "Warning  Failed   kubelet  Error: ImagePullBackOff",
        ], **common)
    if problem == "secret":
        return Pod(status="CreateContainerConfigError", ready=False, restarts=0, events=[
            f'Normal   Pulled   kubelet  Container image "{image}" already present on machine',
            'Warning  Failed   kubelet  Error: secret "db-credentials" not found',
        ], **common)
    if problem == "db":
        return Pod(status="CrashLoopBackOff", ready=False, restarts=CRASH_RESTARTS,
                   last_terminated={"reason": "Error", "exitCode": 1}, events=[
                       f'Normal   Pulled   kubelet  Container image "{image}" already present on machine',
                       f"Normal   Started  kubelet  Started container {w.name}",
                       f"Warning  BackOff  kubelet  Back-off restarting failed container {w.name} in pod {name}",
                   ], **common)
    # probe: the container runs but the readiness probe never passes
    return Pod(status="Running", ready=False, restarts=0, events=[
        f"Normal   Started    kubelet  Started container {w.name}",
        "Warning  Unhealthy  kubelet  Readiness probe failed: HTTP probe failed with statuscode: 404",
    ], **common)


def _cpu_curve(rps_per_pod: float, per_request: float, limit: float, idle: float):
    """Returns (cores used, throttle ratio, latency factor) for one pod."""
    demand = rps_per_pod * per_request + idle
    util = demand / limit if limit > 0 else 0.0
    if util <= 0.8:
        return demand, 0.0, 1.0
    return min(demand, limit), min(0.99, 1 - 0.8 / util), 1 + 25 * (util - 0.8)


def _pool_demand(pods: int, rps: float, pool: int) -> int:
    if pods <= 0:
        return 0
    # one connection per pod at light load, one more per 20 rps a pod serves
    per_pod = min(pool, 1 + int((rps / pods) // 20))
    return pods * per_pod


def analyze(state: SimState) -> Analysis:
    w = state.workloads
    database_up = db_up(state)
    traffic = TRAFFICGEN_RPS + state.load_rps

    pods: list[Pod] = []
    active_pods: dict[str, list[Pod]] = {}

    # --- postgres -------------------------------------------------------
    pg = w["postgres"]
    pg_pods = []
    if pg.replicas > 0 and start_problem(state, pg, pg.active) is None:
        for i in range(pg.replicas):
            pg_pods.append(Pod(
                name=pod_name(pg, pg.active, i), app="postgres", kind=pg.kind,
                revision=_revision_of(pg, pg.active), image=pg.image if pg.template() == pg.active
                else f"{pg.image_repo}:{pg.active['image_tag']}", status="Running", ready=True,
                restarts=0, age_s=int(state.clock - pg.rolled_at), template=pg.active,
                events=[f"Normal   Started  kubelet  Started container postgres"]))
    pods.extend(pg_pods)
    active_pods["postgres"] = pg_pods

    # --- connection demand ------------------------------------------------
    max_conn = int(_env_float(pg.active["env"], "POSTGRES_MAX_CONNECTIONS") or 100)
    available = max(0, max_conn - RESERVED_PG_CONNECTIONS)
    demand = 0
    for name in DB_CLIENTS:
        pool = int(_env_float(w[name].active["env"], "DB_POOL_SIZE") or 5)
        demand += _pool_demand(w[name].replicas, traffic, pool)
    exhaustion = 0.0
    if database_up and demand > available:
        exhaustion = (demand - available) / demand

    # --- app pods -------------------------------------------------------
    ready_count: dict[str, int] = {}
    for name in ("payments", "orders", "gateway"):
        wl = w[name]
        active = wl.active
        if name in DB_CLIENTS:
            ready = database_up and db_target_ok(active["env"])
        elif name == "gateway":
            ready = ready_count.get("orders", 0) > 0
        else:
            ready = True
        oom = leaks(active)
        plist = []
        for i in range(wl.replicas):
            events = [f"Normal   Started  kubelet  Started container {name}"]
            if not ready:
                events.append("Warning  Unhealthy  kubelet  Readiness probe failed: HTTP probe failed with statuscode: 503")
            if oom:
                events.append(f"Warning  BackOff  kubelet  Back-off restarting failed container {name}")
            plist.append(Pod(
                name=pod_name(wl, active, i), app=name, kind=wl.kind,
                revision=_revision_of(wl, active), image=f"{wl.image_repo}:{active['image_tag']}",
                status="Running", ready=ready, restarts=OOM_RESTARTS if oom else 0,
                age_s=int(state.clock - wl.rolled_at) if not oom else 95, template=active,
                last_terminated={"reason": "OOMKilled", "exitCode": 137} if oom else None,
                events=events, problem="oom" if oom else (None if ready else "not_ready")))
        desired = wl.template()
        if desired != active and wl.replicas > 0:
            problem = start_problem(state, wl, desired)
            if problem:
                plist.append(_stuck_pod(state, wl, desired, problem))
        ready_count[name] = sum(1 for p in plist if p.ready)
        active_pods[name] = [p for p in plist if p.template == active]
        pods.extend(plist)

    # --- traffic flow -----------------------------------------------------
    flows = {name: ServiceFlow() for name in APP_NAMES}
    metrics: dict[str, ServiceMetrics] = {}
    business = {name: 0.0 for name in APP_NAMES}

    def own_failure(name: str) -> tuple[float, float, str | None]:
        """(failure before the downstream call, failure after it, kind)."""
        active = w[name].active
        rate = min(1.0, max(0.0, _env_float(active["env"], "CHAOS_ERROR_RATE")))
        pre, kind = rate, ("chaos_error" if rate > 0 else None)
        if name in DB_CLIENTS and exhaustion > 0:
            pre = 1 - (1 - pre) * (1 - exhaustion)
            kind = kind or "conn_exhausted"
        post = 0.0
        if is_buggy(active):
            kind = "buggy"
            # the orders bug reads the payments response; elsewhere it fails up front
            if name == "orders":
                post = 1.0
            else:
                pre = 1.0
        return pre, post, kind

    business["gateway"] = traffic if ready_count["gateway"] > 0 else 0.0
    g_fail, _, g_kind = own_failure("gateway")
    business["orders"] = business["gateway"] * (1 - g_fail) if ready_count["orders"] > 0 else 0.0
    o_pre, o_post, o_kind = own_failure("orders")
    o_fail = 1 - (1 - o_pre) * (1 - o_post)
    business["payments"] = business["orders"] * (1 - o_pre) if ready_count["payments"] > 0 else 0.0
    p_fail, _, p_kind = own_failure("payments")

    payments_unreachable = business["orders"] * (1 - o_pre) > 0 and ready_count["payments"] == 0
    p_seen = 1.0 if payments_unreachable else p_fail
    o_total = 1 - (1 - o_pre) * (1 - p_seen) * (1 - o_post)
    orders_unreachable = business["gateway"] * (1 - g_fail) > 0 and ready_count["orders"] == 0
    o_seen = 1.0 if orders_unreachable else o_total
    g_total = 1 - (1 - g_fail) * (1 - o_seen)

    flows["payments"] = ServiceFlow(own_error=p_fail, own_error_kind=p_kind)
    flows["orders"] = ServiceFlow(own_error=o_fail, own_error_kind=o_kind, downstream_error=p_seen,
                                  downstream_unreachable=payments_unreachable)
    flows["gateway"] = ServiceFlow(own_error=g_fail, own_error_kind=g_kind, downstream_error=o_seen,
                                   downstream_unreachable=orders_unreachable)
    total_err = {"gateway": g_total, "orders": o_total, "payments": p_fail}

    # latency, bottom-up
    p95_chain: dict[str, float] = {}
    for name, child in (("payments", None), ("orders", "payments"), ("gateway", "orders")):
        wl = w[name]
        limit = _cpu(wl.active["cpu_limit"])
        n_ready = max(1, ready_count[name])
        cores, throttle, factor = _cpu_curve(business[name] / n_ready, CPU_PER_REQUEST[name], limit, IDLE_CPU[name])
        added = _env_float(wl.active["env"], "PROCESSING_DELAY_MS")
        own = BASE_P95_S[name] * factor + added / 1000
        flows[name].latency_ms_added = added
        flows[name].cpu_factor = factor
        flows[name].own_p95_s = own
        calls_child = child is not None and business[child] > 0
        p95 = own + (p95_chain[child] if calls_child else 0.0)
        p95_chain[name] = p95

        n_pods = len(active_pods[name])
        probe_rps = n_pods * (LIVENESS_RPS + READINESS_RPS)
        probe_errors = 0.0 if ready_count[name] > 0 or n_pods == 0 else n_pods * READINESS_RPS
        rps = business[name] + probe_rps
        errors = business[name] * total_err[name] + probe_errors
        db_err = 0.0
        if name in DB_CLIENTS:
            db_err = business[name] * (exhaustion if exhaustion else 0.0)
            if not database_up or not db_target_ok(wl.active["env"]):
                db_err += n_pods * READINESS_RPS
        mem_limit = _mem_bytes(wl.active["memory_limit"])
        memory = int(0.97 * mem_limit) if leaks(wl.active) else BASE_MEMORY_MB(name)
        metrics[name] = ServiceMetrics(
            service=name, rps=round(rps, 4), business_rps=round(business[name], 4),
            error_ratio=round(errors / rps, 4) if rps > 0 else 0.0,
            p95_s=round(p95 if business[name] > 0 else 0.004, 4),
            db_errors_per_s=round(db_err, 4), cpu_cores=round(cores, 4), cpu_limit_cores=limit,
            throttle_ratio=round(throttle, 4), memory_bytes=memory, memory_limit_bytes=mem_limit,
            restarts=sum(p.restarts for p in pods if p.app == name),
            ready_pods=ready_count[name], desired_pods=wl.replicas)

    pg_limit = _mem_bytes(pg.active["memory_limit"])
    metrics["postgres"] = ServiceMetrics(
        service="postgres", cpu_cores=IDLE_CPU["postgres"] if pg_pods else 0.0,
        cpu_limit_cores=_cpu(pg.active["cpu_limit"]), memory_bytes=BASE_MEMORY_MB("postgres") if pg_pods else 0,
        memory_limit_bytes=pg_limit, ready_pods=len(pg_pods), desired_pods=pg.replicas)

    return Analysis(pods=pods, metrics=metrics, flows=flows, conn_exhaustion=exhaustion, db_up=database_up)


def BASE_MEMORY_MB(name: str) -> int:  # noqa: N802 - reads like the constant table it wraps
    return BASE_MEMORY_MI[name] * 1024**2
