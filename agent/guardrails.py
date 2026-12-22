"""Guardrails between the LLM and the cluster.

- The model may call only read-only tools (allowlist) inside allowed namespaces.
- A call budget caps tool calls per diagnosis (AGENT_MAX_TOOL_CALLS, default 15).
- Every tool result and log entry is redacted before it is stored or sent.
- Proposed actions are validated against the action allowlist and limits; anything
  else (deleting data, other namespaces, unknown tools) is blocked.
"""

from __future__ import annotations

import os
import re

from agent.taxonomy import ACTION_TARGETS, ACTION_TOOLS
from mcp_server import redaction as _redaction
from mcp_server.text import ALLOWED_NAMESPACES
from mcp_server.tools.actions import check_limits
from mcp_server.tools.read_only import READ_ONLY_NAMES

READ_ONLY_TOOLS = tuple(READ_ONLY_NAMES)
ALLOWED_TARGETS = tuple(ACTION_TARGETS)
DEFAULT_MAX_TOOL_CALLS = 15
ACTION_ARGS = {"restart": {"deployment"}, "rollback": {"deployment", "revision"}, "scale": {"deployment", "replicas"}}


class BudgetExceeded(Exception):
    pass


class CallBudget:
    def __init__(self, max_calls: int | None = None):
        if max_calls is None:
            try:
                max_calls = int(os.environ.get("AGENT_MAX_TOOL_CALLS", DEFAULT_MAX_TOOL_CALLS))
            except ValueError:
                max_calls = DEFAULT_MAX_TOOL_CALLS
        self.max_calls = max_calls
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.max_calls - self.used)

    @property
    def exhausted(self) -> bool:
        return self.used >= self.max_calls

    def spend(self) -> None:
        if self.exhausted:
            raise BudgetExceeded(f"tool call budget of {self.max_calls} used up")
        self.used += 1


# ------------------------------------------------------------------ redaction
# Lives in mcp_server so the server can redact tool output before truncating it.
redact = _redaction.redact
redact_obj = _redaction.redact_obj


# ------------------------------------------------------------------ terminal output
# C0/C1 controls except newline, plus bidi overrides and zero-width characters, which
# can make text read differently from what it is (U+202E reverses the rest of a line)
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def printable(text) -> str:
    """Model-written text made safe to print to the approver's terminal: every
    C0/C1 control character except newline (ESC, CR, backspace, CSI, ...) and every
    bidi or zero-width character becomes
    '?', so the text cannot move the cursor or overwrite the lines a human reads
    before typing y."""
    return _CONTROL.sub("?", text if isinstance(text, str) else str(text))


# ------------------------------------------------------------------ tool calls
def check_tool_call(name: str, args) -> str | None:
    """Return why a model tool call is refused, or None if it may run."""
    if name in ACTION_TOOLS:
        return (f"'{name}' changes the cluster and cannot be called during diagnosis; "
                "propose it in submit_diagnosis.proposed_actions and a human will decide")
    if name not in READ_ONLY_TOOLS:
        return f"unknown tool '{name}'; available: {', '.join(READ_ONLY_TOOLS)}"
    if not isinstance(args, dict):
        return "tool arguments must be a JSON object"
    namespace = args.get("namespace")
    if namespace is not None and namespace not in ALLOWED_NAMESPACES:
        return f"namespace '{namespace}' not allowed (only {', '.join(ALLOWED_NAMESPACES)})"
    return None


def validate_action(action: dict) -> str | None:
    """Return why a proposed action is blocked, or None if a human may approve it."""
    if not isinstance(action, dict):
        return "action must be an object"
    tool = action.get("tool")
    if tool not in ACTION_TOOLS:
        return f"'{tool}' is not an allowed action ({', '.join(ACTION_TOOLS)}); nothing that deletes data is allowed"
    args = action.get("args")
    if not isinstance(args, dict):
        return "action args must be an object"
    extra = set(args) - ACTION_ARGS[tool]
    if extra:
        return f"unexpected argument(s) for {tool}: {', '.join(sorted(extra))}"
    missing = ACTION_ARGS[tool] - set(args)
    if missing:
        return f"missing argument(s) for {tool}: {', '.join(sorted(missing))}"
    return check_limits(tool, args)
