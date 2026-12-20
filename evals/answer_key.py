"""Answer keys (`incidents/<id>.yaml`). Only the eval reads them; the agent never does."""

from __future__ import annotations

from pathlib import Path

import yaml

INCIDENT_DIR = Path(__file__).resolve().parent.parent / "incidents"


def load_answer_key(incident_id: str) -> dict:
    path = INCIDENT_DIR / f"{incident_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"no answer key for {incident_id}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def list_answer_keys() -> list[dict]:
    return [load_answer_key(p.stem) for p in sorted(INCIDENT_DIR.glob("INC-*.yaml"))]
