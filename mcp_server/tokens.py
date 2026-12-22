"""Single-use HMAC-SHA256 approval tokens for action tools.

A token is `base64url(payload).hex(hmac)`, payload = {tool, args, nonce, exp}.
`agent/approval.py` mints one after a human types `y`; the action tool
verifies it is for exactly this tool and these args, not expired, and not
used before.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

DEFAULT_TTL_S = 120


class InvalidToken(Exception):
    pass


def approval_key() -> str:
    return os.environ.get("OPSPILOT_APPROVAL_KEY", "")


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _sign(body: str, key: str) -> str:
    return hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()


def mint(tool: str, args: dict, key: str, ttl_s: int = DEFAULT_TTL_S, now: float | None = None) -> str:
    if not key or len(key) < 16:
        raise InvalidToken("approval key missing or shorter than 16 characters (set OPSPILOT_APPROVAL_KEY)")
    now = time.time() if now is None else now
    payload = {"tool": tool, "args": args, "nonce": secrets.token_hex(16), "exp": int(now + ttl_s)}
    body = base64.urlsafe_b64encode(_canonical(payload).encode()).decode().rstrip("=")
    return f"{body}.{_sign(body, key)}"


class NonceRegistry:
    """Remembers used nonces until they expire; optionally persisted to a file
    so a restarted MCP server still rejects replays.

    Fails closed: if the file exists but cannot be read or parsed, every
    verification is refused (InvalidToken) until a person fixes or removes it,
    because starting empty would accept used tokens again. Writes go to a temp
    file in the same directory and replace the old file atomically."""

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._used: dict[str, int] = {}

    def _load(self) -> dict[str, int]:
        if not (self.path and self.path.exists()):
            return dict(self._used)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"expected a JSON object, got {type(data).__name__}")
            return {str(k): int(v) for k, v in data.items()}
        except (OSError, ValueError, TypeError) as exc:
            raise InvalidToken(f"nonce registry {self.path} is unreadable ({exc}); refusing all tokens until it "
                               "is fixed or removed") from None

    def _save(self, used: dict[str, int]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(used, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def consume(self, nonce: str, exp: int, now: float) -> None:
        with self._lock:
            used = {k: v for k, v in self._load().items() if v >= now}
            if nonce in used:
                raise InvalidToken("token already used")
            used[nonce] = exp
            if self.path:
                try:
                    self._save(used)
                except OSError as exc:  # not recorded -> could be replayed after a restart -> refuse
                    raise InvalidToken(f"nonce registry {self.path} could not be written ({exc})") from None
            self._used = used


def verify(token: str, tool: str, args: dict, key: str, registry: NonceRegistry,
           now: float | None = None) -> dict:
    """Return the payload or raise InvalidToken. Consumes the token."""
    if not key or len(key) < 16:  # the same floor as mint(): a short key can be guessed
        raise InvalidToken("approval key missing or shorter than 16 characters on the server")
    now = time.time() if now is None else now
    try:
        body, sig = token.split(".", 1)
    except (AttributeError, ValueError):
        raise InvalidToken("malformed token") from None
    if not hmac.compare_digest(_sign(body, key).encode(), sig.encode("utf-8", "replace")):  # bytes: any sig
        raise InvalidToken("bad signature")
    try:
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:
        raise InvalidToken("malformed token") from None
    if payload.get("tool") != tool:
        raise InvalidToken(f"token is for {payload.get('tool')!r}, not {tool!r}")
    if _canonical(payload.get("args")) != _canonical(args):
        raise InvalidToken("token was approved for different arguments")
    if int(payload.get("exp", 0)) < now:
        raise InvalidToken("token expired")
    registry.consume(str(payload.get("nonce")), int(payload["exp"]), now)
    return payload
