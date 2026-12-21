"""State of the simulated cluster and its JSON store."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

NAMESPACE = "opspilot"
APP_NAMES = ("gateway", "orders", "payments")
WORKLOAD_NAMES = APP_NAMES + ("postgres",)
SECRET_NAME = "db-credentials"
DEFAULT_STATE_PATH = ".sim/state.json"
# Tag of the images built with APP_VARIANT=buggy (a release that has a bug).
# A version-like tag, so the rollout history does not name the fault.
BUGGY_IMAGE_TAG = "1.1.0"

# Alert thresholds the PrometheusRule uses unless chaos overrides them.
DEFAULT_THRESHOLDS = {"HighErrorRate": 0.05, "HighLatencyP95": 1.0}

# Template fields that make up a pod template (a change makes a new revision).
TEMPLATE_FIELDS = ("image_tag", "env", "cpu_limit", "memory_limit", "readiness_path", "restart_gen")


@dataclass
class Workload:
    name: str
    kind: str  # Deployment | StatefulSet
    replicas: int
    image_repo: str
    image_tag: str
    env: dict[str, str]
    cpu_limit: str
    memory_limit: str
    readiness_path: str | None
    port: int | None
    restart_gen: int = 0
    # template the running (available) pods use; differs from the desired
    # template while a rollout is stuck
    active: dict = field(default_factory=dict)
    revisions: list[dict] = field(default_factory=list)
    rolled_at: float = 0.0
    # clock of the last pod-template change (age of a stuck rollout pod)
    changed_at: float = 0.0

    def template(self) -> dict:
        return {f: copy.deepcopy(getattr(self, f)) for f in TEMPLATE_FIELDS}

    def apply_template(self, template: dict) -> None:
        for f in TEMPLATE_FIELDS:
            setattr(self, f, copy.deepcopy(template[f]))

    @property
    def image(self) -> str:
        return f"{self.image_repo}:{self.image_tag}"


@dataclass
class SimState:
    workloads: dict[str, Workload]
    secrets: list[str]
    load_rps: int = 0
    alert_thresholds: dict[str, float] = field(default_factory=dict)
    good_tag: str = "dev"
    clock: float = 0.0
    # clock value when each missing secret was deleted
    secret_deleted_at: dict[str, float] = field(default_factory=dict)

    def threshold(self, alert: str) -> float:
        return self.alert_thresholds.get(alert, DEFAULT_THRESHOLDS[alert])

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SimState":
        data = dict(data)
        data["workloads"] = {k: Workload(**v) for k, v in data["workloads"].items()}
        return cls(**data)


def _app(name, port, env, cpu, mem, good_tag, now):
    w = Workload(
        name=name,
        kind="Deployment",
        replicas=1,
        image_repo=f"opspilot-{name}",
        image_tag=good_tag,
        env={"APP_VERSION": good_tag, "LOG_LEVEL": "INFO", **env},
        cpu_limit=cpu,
        memory_limit=mem,
        readiness_path="/ready",
        port=port,
        rolled_at=now - 3600,
    )
    return w


def baseline(good_tag: str = "dev", now: float | None = None) -> SimState:
    """Healthy cluster right after `make up`."""
    now = time.time() if now is None else now
    db_env = {"DB_HOST": "postgres", "DB_PORT": "5432", "DB_POOL_SIZE": "5"}
    workloads = {
        "gateway": _app("gateway", 8000, {"ORDERS_URL": "http://orders:8001"}, "500m", "256Mi", good_tag, now),
        "orders": _app(
            "orders", 8001,
            {**db_env, "DB_NAME": "orders", "DB_USER": "orders", "PAYMENTS_URL": "http://payments:8002"},
            "500m", "256Mi", good_tag, now,
        ),
        "payments": _app(
            "payments", 8002, {**db_env, "DB_NAME": "payments", "DB_USER": "payments"},
            "1000m", "512Mi", good_tag, now,
        ),
        "postgres": Workload(
            name="postgres",
            kind="StatefulSet",
            replicas=1,
            image_repo="postgres",
            image_tag="16",
            env={"POSTGRES_MAX_CONNECTIONS": "100", "PGDATA": "/var/lib/postgresql/data/pgdata"},
            cpu_limit="500m",
            memory_limit="512Mi",
            readiness_path=None,
            port=5432,
            rolled_at=now - 3600,
        ),
    }
    for w in workloads.values():
        w.active = w.template()
        w.revisions = [{"revision": 1, "template": w.template(), "change_cause": "initial deploy",
                        "created": now - 3600}]
    return SimState(workloads=workloads, secrets=[SECRET_NAME], good_tag=good_tag, clock=now)


def spec_view(state: SimState) -> dict:
    """What run/restore must leave identical: specs, not history or clocks."""

    def strip(t: dict) -> dict:
        return {k: v for k, v in t.items() if k != "restart_gen"}

    return {
        "workloads": {
            name: {"replicas": w.replicas, "desired": strip(w.template()), "active": strip(w.active)}
            for name, w in sorted(state.workloads.items())
        },
        "secrets": sorted(state.secrets),
        "load_rps": state.load_rps,
        "alert_thresholds": dict(sorted(state.alert_thresholds.items())),
    }


class SimStore:
    """Keeps the simulated cluster in a JSON file so separate processes
    (chaos CLI, MCP server, agent, eval) share one cluster."""

    def __init__(self, path: str | os.PathLike | None = None, good_tag: str | None = None):
        self.path = Path(path or os.environ.get("OPSPILOT_SIM_STATE", DEFAULT_STATE_PATH))
        self.good_tag = good_tag or os.environ.get("IMAGE_TAG", "dev")

    def load(self) -> SimState:
        if not self.path.exists():
            state = baseline(self.good_tag)
            self.save(state)
            return state
        return SimState.from_dict(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, state: SimState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state.to_dict(), indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    @contextlib.contextmanager
    def mutate(self):
        state = self.load()
        yield state
        self.save(state)

    def reset(self) -> SimState:
        state = baseline(self.good_tag)
        self.save(state)
        return state
