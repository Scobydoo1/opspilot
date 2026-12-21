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
_REDACTED = "[REDACTED]"
# Key names whose value is hidden. "token" but not "tokens" (max_tokens, input_tokens
# are counts); any name ending in _key or -key (OPSPILOT_APPROVAL_KEY, SECRET_KEY).
_KEY_WORDS = (r"(?:password|passwd|pwd|passphrase|secret|token(?!s)|api[_-]?key|access[_-]?key|private[_-]?key"
              r"|credentials?|[_-]key(?![\w.-]))")
# A Kubernetes object name (DNS-1123). Under the key secret / secretName / secret_name
# it names a Secret (kube_secret_info{secret="db-credentials"}, a volume's secretName):
# a reference, not a value, and the model needs it to diagnose a missing Secret.
_K8S_NAME = re.compile(r"[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?")
_SECRET_NAME_KEYS = ("secret", "secretName", "secret_name")


def _redact_pair(m: re.Match) -> str:
    quote, key, sep, value = m.group(1), m.group(2), m.group(3), m.group(4)
    if key in _SECRET_NAME_KEYS and _K8S_NAME.fullmatch(value.strip("\"'")):
        return m.group(0)
    return f"{quote}{key}{quote}{sep}{_REDACTED}"


_PATTERNS = [
    # key=value / key: value / "key": "value"  (value not starting with '<', which marks a reference)
    (re.compile(r"""(?ix)
        (["']?)\b([\w.-]*""" + _KEY_WORDS + r"""[\w.-]*)\1     # key, optionally quoted
        (\s*[:=]\s*)                                            # separator
        (?!<|\[REDACTED)                                        # keep '<set to the key ...>' references
        ("[^"\n]*"|'[^'\n]*'|[^\s,;}\]"'][^\s,;}\]"']*)          # value
    """), _redact_pair),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^:/\s@]+:)([^@\s/]+)(@)"), lambda m: m.group(1) + _REDACTED + m.group(3)),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+"), lambda m: m.group(1) + _REDACTED),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]+"), lambda m: _REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), lambda m: _REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), lambda m: _REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), lambda m: _REDACTED),           # GitHub tokens
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), lambda m: _REDACTED),         # GitHub fine-grained PAT
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]+"), lambda m: _REDACTED),             # Slack tokens
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), lambda m: _REDACTED),
]


def redact(text: str) -> str:
    if not isinstance(text, str) or not text:
        return text
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


# ------------------------------------------------------------------ terminal output
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def printable(text) -> str:
    """Model-written text made safe to print to the approver's terminal: every
    C0/C1 control character except newline (ESC, CR, backspace, CSI, ...) becomes
    '?', so the text cannot move the cursor or overwrite the lines a human reads
    before typing y."""
    return _CONTROL.sub("?", text if isinstance(text, str) else str(text))


def _hide_value(key, value) -> bool:
    """A string value under a secret-like key name (but not a Secret's name)."""
    if not (isinstance(key, str) and isinstance(value, str) and value and not value.startswith("<")):
        return False
    if key in _SECRET_NAME_KEYS and _K8S_NAME.fullmatch(value):
        return False
    return re.fullmatch(r"(?i)[\w.-]*" + _KEY_WORDS + r"[\w.-]*", key) is not None


def redact_obj(obj):
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: (_REDACTED if _hide_value(k, v) else redact_obj(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj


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
