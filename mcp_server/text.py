"""Compact text formatting shared by both backends, so the agent sees the
same shapes from the simulator and from a real cluster."""

from __future__ import annotations

import os
from datetime import datetime, timezone

from mcp_server.redaction import hide_value
from mcp_server.system import system

DEFAULT_MAX_CHARS = 4000


def namespace_refusal(namespace: str) -> str | None:
    """Why pods in this namespace may not be read, or None."""
    allowed = system().read_namespaces
    return None if namespace in allowed else f"namespace {namespace!r} not allowed ({', '.join(allowed)} only)"


def max_chars() -> int:
    try:
        return int(os.environ.get("TOOL_MAX_CHARS", DEFAULT_MAX_CHARS))
    except ValueError:
        return DEFAULT_MAX_CHARS


def truncate(text: str, limit: int | None = None) -> str:
    limit = max_chars() if limit is None else limit
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars; narrow the query]"


def age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 120:
        return f"{seconds}s"
    if seconds < 7200:
        return f"{seconds // 60}m"
    if seconds < 172800:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def parse_ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows)] if rows else [len(h) for h in headers]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    return "\n".join([fmt.format(*headers)] + [fmt.format(*map(str, r)) for r in rows])


def pods_table(rows: list[dict]) -> str:
    """rows: name, ready, status, restarts, age, image."""
    if not rows:
        return "No pods found."
    return table(["NAME", "READY", "STATUS", "RESTARTS", "AGE", "IMAGE"],
                 [[r["name"], r["ready"], r["status"], r["restarts"], r["age"], r["image"]] for r in rows])


def _env(k: str, v) -> str:
    """An env value as shown in a diff: literal values of secret-like names (DB_PASSWORD,
    API_TOKEN) are hidden; references such as <from secret> stay."""
    return "<literal value hidden>" if hide_value(k, v) else v


def template_diff(old: dict | None, new: dict) -> str:
    """Human summary of what changed between two pod templates
    (keys: image, env (dict), cpu_limit, memory_limit, readiness_path, restarted_at)."""
    if old is None:
        return "-"
    changes = []
    if old.get("image") != new.get("image"):
        o, n = old.get("image", ""), new.get("image", "")
        if o.rsplit(":", 1)[0] == n.rsplit(":", 1)[0]:
            changes.append(f"image {o.rsplit(':', 1)[-1]} -> {n.rsplit(':', 1)[-1]}")
        else:
            changes.append(f"image {o} -> {n}")
    oe, ne = old.get("env", {}), new.get("env", {})
    for k in sorted(set(oe) | set(ne)):
        if k not in oe:
            changes.append(f"env +{k}={_env(k, ne[k])}")
        elif k not in ne:
            changes.append(f"env -{k}")
        elif oe[k] != ne[k]:
            changes.append(f"env {k} {_env(k, oe[k])} -> {_env(k, ne[k])}")
    for key, label in (("cpu_limit", "cpu limit"), ("memory_limit", "memory limit"),
                       ("readiness_path", "readiness path")):
        if old.get(key) != new.get(key):
            changes.append(f"{label} {old.get(key)} -> {new.get(key)}")
    if old.get("restarted_at") != new.get("restarted_at") and not changes:
        changes.append("restart (template annotation only)")
    return "; ".join(changes) or "no template change"


def history_table(deployment: str, revisions: list[dict], note: str = "") -> str:
    """revisions: revision, age, image, ready, template (for diffs), oldest first."""
    if not revisions:
        return f"no rollout history for {deployment}"
    rows, prev = [], None
    for r in revisions:
        rows.append([r["revision"], r["age"], r["image"], r["ready"], template_diff(prev, r["template"])])
        prev = r["template"]
    head = f"{deployment}: current revision {revisions[-1]['revision']}" + (f" ({note})" if note else "")
    return head + "\n" + table(["REVISION", "CREATED", "IMAGE", "READY", "CHANGES vs previous"], rows)


def alerts_text(alerts: list[dict]) -> str:
    if not alerts:
        return f"no firing alerts in namespace {system().namespace}"
    lines = [f"{len(alerts)} firing alert(s):"]
    for a in alerts:
        lab = a.get("labels", {})
        where = " ".join(f"{k}={lab[k]}" for k in ("service", "pod", "container") if k in lab)
        summary = a.get("annotations", {}).get("description") or a.get("annotations", {}).get("summary", "")
        lines.append(f"- {lab.get('alertname')} [{lab.get('severity', '?')}] {where} since {a.get('startsAt', '?')}: {summary}")
    return "\n".join(lines)


MAX_SERIES = 30  # series shown per PromQL answer


def vector_text(query: str, samples: list[tuple[dict, float]], note: str = "") -> str:
    """At most MAX_SERIES series; says "showing 30 of N series" when it cuts."""
    if not samples:
        return f"query: {query}\nno data"
    notes = [note] if note else []
    if len(samples) > MAX_SERIES:
        notes.append(f"showing {MAX_SERIES} of {len(samples)} series")
    lines = [f"query: {query}" + (f" ({'; '.join(notes)})" if notes else "")]
    for labels, value in samples[:MAX_SERIES]:
        lab = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
        lines.append(f"{{{lab}}} {value:.4g}")
    return "\n".join(lines)


def trace_text(trace_id: str, spans: list[dict]) -> str:
    """spans: span_id, parent_id, service, name, duration_ms, status (root first)."""
    if not spans:
        return f"trace {trace_id} not found"
    children: dict[str | None, list[dict]] = {}
    ids = {s["span_id"] for s in spans}
    for s in spans:
        parent = s["parent_id"] if s["parent_id"] in ids else None
        children.setdefault(parent, []).append(s)
    root_ms = max(s["duration_ms"] for s in children.get(None, spans))
    lines = [f"trace {trace_id} duration {root_ms:.1f} ms"]

    def walk(parent, depth):
        for s in children.get(parent, []):
            share = f" ({100 * s['duration_ms'] / root_ms:.0f}%)" if root_ms else ""
            status = "" if s.get("status", "OK") == "OK" else f" {s['status']}"
            lines.append(f"{'  ' * depth}- {s['service']} {s['name']} {s['duration_ms']:.1f} ms{share}{status}")
            walk(s["span_id"], depth + 1)

    walk(None, 0)
    return "\n".join(lines)
