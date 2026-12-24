"""The system OpsPilot looks after, read from one file (system.yaml).

    python -m mcp_server.system [path]     # check a file and print what it means

OPSPILOT_SYSTEM chooses another file (relative paths start at the repo root). A mistake in it
stops with a reason instead of falling back to a default: these names are also the limits of
what a person can approve.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "system.yaml"
ENV = "OPSPILOT_SYSTEM"
ALERTING = "alerting"  # always a possible component: a false alarm is the alert rule's fault
KINDS = ("deployment", "statefulset")
_DNS = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")
_LABEL, _LABEL_VALUE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*"), re.compile(r"[\w.-]+")
_REQUIRED = {"namespace", "alert_label", "workloads", "description", "metrics"}
_KEYS = _REQUIRED | {"extra_read_namespaces", "database", "secrets", "logs", "fix_notes"}


class SystemConfigError(ValueError):
    """system.yaml (or the file OPSPILOT_SYSTEM names) cannot be used; the text says why."""


@dataclass(frozen=True)
class System:
    path: Path
    namespace: str
    extra_read_namespaces: tuple[str, ...]
    alert_label: tuple[str, str]
    kinds: dict[str, str]             # workload -> deployment | statefulset, in request order
    protected: tuple[str, ...]        # single-replica workloads: scale to exactly 1 and nothing else
    database: str | None
    secrets: tuple[str, ...]
    description: str
    metrics: str
    logs: str
    fix_notes: str

    @property
    def targets(self) -> tuple[str, ...]:
        return tuple(self.kinds)

    @property
    def services(self) -> tuple[str, ...]:
        return tuple(t for t in self.kinds if t not in self.protected)

    @property
    def components(self) -> tuple[str, ...]:
        return (*self.kinds, *self.secrets, ALERTING)

    @property
    def read_namespaces(self) -> tuple[str, ...]:
        return (self.namespace, *self.extra_read_namespaces)

    @property
    def alert_filters(self) -> list[str]:
        """Alertmanager matchers for the alerts that belong to this system."""
        name, value = self.alert_label
        return [f'namespace="{self.namespace}"', f'{name}="{value}"']


def any_of(names, quote: str = "`") -> str:
    """`a`, `b` or `c`"""
    names = [f"{quote}{n}{quote}" for n in names]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def fill(template: str, values: dict[str, str]) -> str:
    """Replace every {{name}} once; inserted text is not looked at again. An unknown name is a bug."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template)


def load(path: Path) -> System:
    def bad(reason: str) -> SystemConfigError:
        return SystemConfigError(f"{path}: {reason}")

    def names(key: str, values) -> tuple[str, ...]:
        if not isinstance(values, (list, tuple)):
            raise bad(f"{key} must be a list")
        for v in values:
            if not isinstance(v, str) or not _DNS.fullmatch(v):
                raise bad(f"{key}: {v!r} is not a Kubernetes name")
        return tuple(values)

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise bad(f"cannot be read ({exc.strerror or exc})") from None
    except yaml.YAMLError as exc:
        raise bad(f"is not valid YAML ({' '.join(str(exc).split())[:200]})") from None
    if not isinstance(raw, dict):
        raise bad("must be a mapping")
    if unknown := sorted(set(raw) - _KEYS, key=str):
        raise bad(f"unknown setting {', '.join(map(str, unknown))} (known: {', '.join(sorted(_KEYS))})")
    if missing := sorted(k for k in _REQUIRED if not raw.get(k)):
        raise bad(f"{', '.join(missing)} is missing or empty")

    read = names("namespace", [raw["namespace"]]) + names("extra_read_namespaces", raw.get("extra_read_namespaces") or [])
    if system_ns := [n for n in read[:1] if n.startswith("kube-")]:
        raise bad(f"namespace {system_ns[0]} belongs to Kubernetes itself; OpsPilot must not act there")

    label = raw["alert_label"]
    if not isinstance(label, dict) or len(label) != 1:
        raise bad("alert_label must be one label, like {opspilot: \"true\"}")
    (label_name, label_value), = label.items()
    if not isinstance(label_name, str) or not _LABEL.fullmatch(label_name) \
            or not isinstance(label_value, str) or not _LABEL_VALUE.fullmatch(label_value):
        raise bad(f"alert_label {label!r}: use a plain name and a quoted text value")

    workloads = raw["workloads"]
    if not isinstance(workloads, dict):
        raise bad("workloads must map names to {kind: deployment | statefulset}")
    names("workloads", list(workloads))
    kinds, protected = {}, []
    for name, spec in workloads.items():
        if not isinstance(spec, dict) or (extra := set(spec) - {"kind", "single_replica"}):
            raise bad(f"workload {name}: unknown setting {', '.join(sorted(map(str, extra))) if isinstance(spec, dict) else spec!r}")
        kind, single = spec.get("kind"), spec.get("single_replica", spec.get("kind") == "statefulset")
        if kind not in KINDS:
            raise bad(f"workload {name}: kind {kind!r} is not one of {', '.join(KINDS)}")
        if not isinstance(single, bool):
            raise bad(f"workload {name}: single_replica must be true or false")
        kinds[name] = kind
        protected += [name] if single else []

    secrets = names("secrets", raw.get("secrets") or [])
    if twice := sorted({c for c in (*kinds, *secrets, ALERTING) if [*kinds, *secrets, ALERTING].count(c) > 1}):
        raise bad(f"{', '.join(twice)} is listed twice (workloads, secrets and the built-in {ALERTING!r} must differ)")
    database = raw.get("database")
    if database is not None and database not in kinds:
        raise bad(f"database {database!r} is not one of the workloads")
    texts = {k: raw.get(k) or "" for k in ("description", "metrics", "logs", "fix_notes")}
    if wrong := [k for k, v in texts.items() if not isinstance(v, str)]:
        raise bad(f"{wrong[0]} must be text")
    return System(path=path, namespace=read[0], extra_read_namespaces=read[1:], alert_label=(label_name, label_value),
                  kinds=kinds, protected=tuple(protected), database=database, secrets=secrets,
                  **{k: v.rstrip("\n") for k, v in texts.items()})


# Read once per process: an edit to the file cannot change the limits of a running agent.
_load_once = lru_cache(maxsize=8)(load)


def system() -> System:
    """The configured system. Call it when a name is needed, not at import: .env is loaded later."""
    found = _load_once((ROOT / (os.environ.get(ENV) or SAMPLE_PATH)).resolve())
    old = os.environ.get("OPSPILOT_NAMESPACE")  # the setting before system.yaml
    if old and old != found.namespace:
        raise SystemConfigError(f"OPSPILOT_NAMESPACE={old} contradicts namespace: {found.namespace} in {found.path}; "
                                "remove OPSPILOT_NAMESPACE from .env")
    return found


def config_problem() -> str | None:
    """Why the configured system cannot be used, or None."""
    try:
        system()
    except SystemConfigError as exc:
        return str(exc)
    return None


def sample_only(what: str) -> str | None:
    """Why `what` cannot run, or None: chaos, the simulator and the evals are the sample system."""
    if problem := config_problem():
        return problem
    if system().path == SAMPLE_PATH.resolve():
        return None
    return f"{what} works on the sample system only; unset {ENV} (now {system().path})"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        s = load(Path(argv[0]).resolve()) if argv else system()
    except SystemConfigError as exc:
        print(f"[opspilot] {exc}")
        return 2
    print(f"{s.path} is valid\n  namespace: {s.namespace} (also readable: {', '.join(s.extra_read_namespaces) or 'none'})\n"
          f"  alerts with: {', '.join(s.alert_filters)}\n  can be restarted, rolled back or scaled to 1-5: "
          f"{', '.join(s.services) or 'none'}\n  can only be scaled back to 1: {', '.join(s.protected) or 'none'}\n"
          f"  a diagnosis can name: {', '.join(s.components)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
