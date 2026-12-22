"""Secret redaction, shared by the MCP server (tool output is redacted before it
is truncated, so a cut cannot leave half a secret) and the agent (every model
input, log entry and printed line)."""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"
# Key names whose value is hidden. "token" but not "tokens" (max_tokens, input_tokens
# are counts); "pass" only as a whole word part (DB_PASS, PGPASS, not passed); any
# name ending in _key or -key (OPSPILOT_APPROVAL_KEY, SECRET_KEY).
KEY_WORDS = (r"(?:password|passwd|pwd|passphrase|pass(?![a-z])|secret|token(?!s)|api[_-]?key|access[_-]?key"
             r"|private[_-]?key|credentials?|authorization|[_-]key(?![\w.-]))")
_KEY_NAME = re.compile(r"(?i)[\w.-]*" + KEY_WORDS + r"[\w.-]*")
# A Kubernetes object name (DNS-1123). Under the key secret / secretName / secret_name
# it names a Secret (kube_secret_info{secret="db-credentials"}, a volume's secretName):
# a reference, not a value, and the model needs it to diagnose a missing Secret.
_K8S_NAME = re.compile(r"[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?")
SECRET_NAME_KEYS = ("secret", "secretName", "SecretName", "secret_name")  # exact case: SECRET is an env var


def is_secret_name(key) -> bool:
    """A key or env var name whose value must not be shown (DB_PASSWORD, API_TOKEN, ...)."""
    return isinstance(key, str) and _KEY_NAME.fullmatch(key) is not None


def _redact_pair(m: re.Match) -> str:
    quote, key, sep, value = m.group(1), m.group(2), m.group(3), m.group(4)
    if key in SECRET_NAME_KEYS and _K8S_NAME.fullmatch(value.strip().strip("\"'")):
        return m.group(0)
    return f"{quote}{key}{quote}{sep}{REDACTED}"


_KEY = r"""(["']?)\b([\w.-]*""" + KEY_WORDS + r"""[\w.-]*)\1"""
_QUOTED = r""""(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'"""
_KEEP_REF = r"(?!<|\[REDACTED)"  # keep '<set to the key ...>' references, and stay idempotent

_PATTERNS = [
    # key: value (YAML, describe, headers): an unquoted value runs to the end of the line,
    # so "password: correct horse battery staple" is hidden whole
    (re.compile(r"(?i)" + _KEY + r"(\s*:\s*)" + _KEEP_REF + r"(" + _QUOTED + r"""|[^\s,;}\]"'][^\n,;}\]"']*)"""),
     _redact_pair),
    # key=value (env, logfmt, query strings): one token, so the next key=value stays readable
    (re.compile(r"(?i)" + _KEY + r"(\s*=\s*)" + _KEEP_REF + r"(" + _QUOTED + r"""|[^\s,;}\]"'&][^\s,;}\]"'&]*)"""),
     _redact_pair),
    # user:password@ in a URL; the password may hold '/' or '@' (greedy to the last '@')
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^:/\s@]+:)(?!\[REDACTED)(\S*)(@)"),
     lambda m: m.group(1) + REDACTED + m.group(3)),
    (re.compile(r"(?i)\b(bearer\s+)(?!\[REDACTED)[A-Za-z0-9._~+/=-]+"), lambda m: m.group(1) + REDACTED),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]+"), lambda m: REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), lambda m: REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), lambda m: REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), lambda m: REDACTED),           # GitHub tokens
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), lambda m: REDACTED),         # GitHub fine-grained PAT
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]+"), lambda m: REDACTED),             # Slack tokens
    # a private key, also when the END line is missing (cut output)
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
     lambda m: REDACTED),
]


def redact(text: str) -> str:
    if not isinstance(text, str) or not text:
        return text
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def hide_value(key, value) -> bool:
    """A string value under a secret-like key name (but not a reference or a Secret's name)."""
    if not (isinstance(value, str) and value and not value.startswith("<")):
        return False
    if key in SECRET_NAME_KEYS and _K8S_NAME.fullmatch(value):
        return False
    return is_secret_name(key)


def redact_obj(obj):
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: (REDACTED if hide_value(k, v) else redact_obj(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj
