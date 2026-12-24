"""Read-only tools. These, plus `submit_diagnosis` (defined by the agent),
are the only tools the LLM is ever given. The docstrings are what the model
reads; make_read_only_tools fills their {{names}} from system.yaml."""

from __future__ import annotations

import inspect
from collections.abc import Callable

from mcp_server.backends.base import Backend
from mcp_server.redaction import redact
from mcp_server.system import any_of, fill, system
from mcp_server.text import truncate

MAX_LOKI_MINUTES = 360  # query_loki look-back is clamped to 1-360 minutes

READ_ONLY_NAMES = ("get_alerts", "get_pods", "describe_pod", "rollout_history", "query_prometheus",
                   "query_loki", "find_slow_traces", "get_trace")


def _guard(fn: Callable[[], str]) -> str:
    try:  # redact first: a cut through a URL password or a PEM key would leave part of it unmatched
        return truncate(redact(fn()))
    except Exception as exc:  # a tool error is an observation for the agent, not a crash
        return truncate(redact(f"error: {type(exc).__name__}: {exc}"))


def make_read_only_tools(backend: Backend) -> dict[str, Callable[..., str]]:
    s = system()

    def get_alerts() -> str:
        """List alerts currently firing for the {{namespace}} namespace (from Alertmanager),
        with labels, severity, start time and description. Start here."""
        return _guard(backend.get_alerts)

    def get_pods(namespace: str = s.namespace) -> str:
        """List pods with ready count, status (e.g. CrashLoopBackOff, ImagePullBackOff),
        restart count, age and image. namespace: {{namespaces}}."""
        return _guard(lambda: backend.get_pods(namespace))

    def describe_pod(name: str) -> str:
        """kubectl-describe style details for one pod in {{namespace}}: image, state, last
        termination reason (e.g. OOMKilled), limits, probes, environment (secret values are
        never shown) and recent events (e.g. failed image pulls, missing secrets, probe failures)."""
        return _guard(lambda: backend.describe_pod(name))

    def rollout_history(deployment: str) -> str:
        """Revisions of a workload ({{workloads}}) with age, image,
        ready pods and what changed versus the previous revision (image tag, env vars, limits,
        probe path). Use it to find recent deploys and the revision number to roll back to."""
        return _guard(lambda: backend.rollout_history(deployment))

    def query_prometheus(promql: str) -> str:
        """Run an instant PromQL query. Useful series: {{metrics}}
        kube_pod_container_status_restarts_total, kube_pod_container_status_last_terminated_reason,
        container_memory_working_set_bytes, container_cpu_usage_seconds_total,
        container_cpu_cfs_throttled_periods_total, kube_pod_container_resource_limits."""
        return _guard(lambda: backend.query_prometheus(promql))

    def query_loki(logql: str, minutes: int = 15) -> str:
        """Search logs with a LogQL log query, newest first, e.g. {app="{{example}}"} |= "error"
        or {app="{{example}}"} | json | level="ERROR". Apps: {{workloads}}.
        {{logs}}minutes: look-back
        window, 1-360."""
        try:
            window = int(minutes)
        except (TypeError, ValueError):
            return f"minutes must be a whole number between 1 and {MAX_LOKI_MINUTES}, got {minutes!r}"
        window = min(max(window, 1), MAX_LOKI_MINUTES)
        return _guard(lambda: backend.query_loki(logql, window))

    def find_slow_traces(service: str, min_duration_ms: int = 1000, limit: int = 5) -> str:
        """Find recent traces (Tempo) that pass through a service and are slower than
        min_duration_ms, with the span that has the most self time in each (its own
        duration minus the time spent in its child spans)."""
        return _guard(lambda: backend.find_slow_traces(service, min_duration_ms, limit))

    def get_trace(trace_id: str) -> str:
        """Show one trace as a span tree with per-span duration and share of the total,
        to see which hop ({{path}}) is slow or failing."""
        return _guard(lambda: backend.get_trace(trace_id))

    tools = {f.__name__: f for f in (get_alerts, get_pods, describe_pod, rollout_history, query_prometheus,
                                     query_loki, find_slow_traces, get_trace)}
    assert tuple(tools) == READ_ONLY_NAMES
    names = {"namespace": s.namespace, "workloads": ", ".join(s.targets), "path": " -> ".join(s.targets),
             "namespaces": any_of([f"'{s.namespace}' (default)", *(f"'{n}'" for n in s.extra_read_namespaces)], quote=""),
             "metrics": s.metrics, "logs": f"{s.logs} " if s.logs else "",
             "example": s.targets[min(1, len(s.targets) - 1)]}
    for f in tools.values():
        f.__doc__ = fill(inspect.getdoc(f), names)
    return tools
