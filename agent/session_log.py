"""Per-diagnosis session log: logs/<UTC timestamp>-<label>.json.

Records every LLM call (the model that answered, usage, stop reason,
duration), tool call (args, redacted result preview, duration), the diagnosis,
approval decisions, action results and totals. `model` is the requested model;
totals["models_used"] lists the models the API says answered (they differ after
a server-side fallback). Everything is redacted before it is written.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from agent.guardrails import redact, redact_obj
from agent.llm import block_to_dict
from agent.pricing import PRICES_CHECKED, cost_usd, usage_dict

PREVIEW_CHARS = 600


class SessionLog:
    def __init__(self, label: str, model: str, backend: str, directory: str | Path = "logs", clock=time.time):
        self.label = re.sub(r"[^A-Za-z0-9_.-]+", "-", label or "session")[:60]
        self.model = model
        self.backend = backend
        self.directory = Path(directory)
        self.clock = clock
        self.started = clock()
        self.data: dict = {"label": self.label, "model": model, "backend": backend,
                           "started_at": datetime.fromtimestamp(self.started, tz=timezone.utc).isoformat(),
                           "alert": None, "llm_calls": [], "tool_calls": [], "events": [], "diagnosis": None,
                           "approvals": [], "actions": []}
        self.path: Path | None = None

    def alert(self, alert: dict) -> None:
        self.data["alert"] = redact_obj(alert)

    def llm_call(self, response, duration_s: float) -> None:
        model = getattr(response, "model", None) or self.model
        usage = usage_dict(getattr(response, "usage", {}) or {})
        blocks = [block_to_dict(b) for b in getattr(response, "content", []) or []]
        summary = []
        for b in blocks:
            if b.get("type") == "text":
                summary.append({"type": "text", "text": redact(b.get("text", ""))[:PREVIEW_CHARS]})
            elif b.get("type") == "tool_use":
                summary.append({"type": "tool_use", "name": b.get("name"), "input": redact_obj(b.get("input"))})
            else:
                summary.append({"type": b.get("type")})
        self.data["llm_calls"].append({
            "model": model, "stop_reason": getattr(response, "stop_reason", None), "usage": usage,
            "cost_usd": cost_usd(model, usage), "duration_s": round(duration_s, 3), "content": summary,
        })

    def tool_call(self, name: str, args, result: str, duration_s: float, refused: bool = False) -> None:
        self.data["tool_calls"].append({
            "name": name, "args": redact_obj(args), "refused": refused, "duration_s": round(duration_s, 3),
            "result_chars": len(result or ""), "result_preview": redact(result or "")[:PREVIEW_CHARS],
        })

    def event(self, kind: str, **data) -> None:
        self.data["events"].append({"kind": kind, "t": round(self.clock() - self.started, 3), **redact_obj(data)})

    def set_diagnosis(self, diagnosis: dict) -> None:
        self.data["diagnosis"] = redact_obj(diagnosis)

    def set_approvals(self, decisions: list[dict]) -> None:
        self.data["approvals"] = redact_obj(decisions)

    def action(self, tool: str, args: dict, result: str) -> None:
        self.data["actions"].append({"tool": tool, "args": redact_obj(args), "result": redact(result)})

    def totals(self) -> dict:
        calls = self.data["llm_calls"]
        costs = [c["cost_usd"] for c in calls]
        return {
            "llm_calls": len(calls),
            "tool_calls": sum(1 for t in self.data["tool_calls"] if not t["refused"]),
            "refused_tool_calls": sum(1 for t in self.data["tool_calls"] if t["refused"]),
            **{k: sum(c["usage"][k] for c in calls) for k in ("input_tokens", "output_tokens",
                                                              "cache_read_input_tokens",
                                                              "cache_creation_input_tokens")},
            "cost_usd": round(sum(costs), 6) if costs and all(c is not None for c in costs) else None,
            "models_used": sorted({c["model"] for c in calls if c["model"]}),
            "prices_checked": PRICES_CHECKED,
            "seconds": round(self.clock() - self.started, 3),
        }

    def save(self) -> Path:
        self.data["totals"] = self.totals()
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.path is None:
            stamp = datetime.fromtimestamp(self.started, tz=timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            self.path = self.directory / f"{stamp}-{self.label}.json"
        self.path.write_text(json.dumps(self.data, indent=1, default=str), encoding="utf-8")
        return self.path
