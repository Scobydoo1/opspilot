"""Chaos scenario files (`chaos/scenarios/<id>.yaml`): how to inject and restore."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

SCENARIO_DIR = Path(__file__).parent / "scenarios"
ALLOWED_OPS = frozenset({
    "scale", "set_image", "set_env", "set_readiness_path", "set_resources", "delete_secret",
    "restore_secret", "start_load", "stop_load", "set_alert_threshold", "reset_alert_thresholds",
    "rollout_restart",
})


class ScenarioError(ValueError):
    pass


@dataclass
class Scenario:
    id: str
    title: str
    inject: list[dict]
    restore: list[dict]
    expected_alerts: list[str]


def _expand(value, good_tag: str):
    if isinstance(value, str):
        return value.replace("${GOOD_TAG}", good_tag)
    if isinstance(value, dict):
        return {k: _expand(v, good_tag) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, good_tag) for v in value]
    return value


def _validate(sid: str, ops: list[dict]) -> list[dict]:
    if not isinstance(ops, list) or not ops:
        raise ScenarioError(f"{sid}: needs a non-empty op list")
    for op in ops:
        if not isinstance(op, dict) or op.get("op") not in ALLOWED_OPS:
            raise ScenarioError(f"{sid}: op not allowed: {op!r}")
    return ops


def load_scenario(sid: str, good_tag: str | None = None) -> Scenario:
    path = SCENARIO_DIR / f"{sid}.yaml"
    if not path.exists():
        raise ScenarioError(f"unknown incident {sid}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    tag = good_tag or os.environ.get("IMAGE_TAG", "dev")
    data = _expand(copy.deepcopy(data), tag)
    return Scenario(
        id=data["id"],
        title=data["title"],
        inject=_validate(sid, data["inject"]),
        restore=_validate(sid, data["restore"]),
        expected_alerts=list(data["expected_alerts"]),
    )


def list_scenarios(good_tag: str | None = None) -> list[Scenario]:
    return [load_scenario(p.stem, good_tag) for p in sorted(SCENARIO_DIR.glob("INC-*.yaml"))]
