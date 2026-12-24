"""Action tools: restart, rollback, scale.

Every call needs `approval_token`, minted by `agent/approval.py` only after a
human typed `y` for exactly this tool and these arguments. The token is
HMAC-signed, expires after 120 s and works once. Limits (the workloads in
system.yaml, 1-5 replicas, single-replica workloads only scaled to exactly 1)
are enforced here too, whatever the token says. The LLM never sees these tools.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

from mcp_server.backends.base import Backend
from mcp_server.system import fill, system
from mcp_server.tokens import InvalidToken, NonceRegistry, approval_key, verify

ACTION_NAMES = ("restart", "rollback", "scale")
MIN_REPLICAS, MAX_REPLICAS = 1, 5


def check_limits(tool: str, args: dict) -> str | None:
    """Return a reason to refuse, or None. Shared with agent/guardrails.py."""
    if tool not in ACTION_NAMES:
        return f"unknown action {tool!r}"
    target = args.get("deployment")
    targets = system().targets
    if target not in targets:
        return f"target {target!r} is not one of {', '.join(targets)}"
    if tool == "scale":
        replicas = args.get("replicas")
        if not isinstance(replicas, int) or isinstance(replicas, bool) or not MIN_REPLICAS <= replicas <= MAX_REPLICAS:
            return f"replicas must be an integer between {MIN_REPLICAS} and {MAX_REPLICAS}"
    if tool == "rollback":
        revision = args.get("revision")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
            return "revision must be a non-negative integer (0 = previous revision)"
    if target in system().protected:
        return _single_replica_limit(tool, target, args)
    return None


def _single_replica_limit(tool: str, target: str, args: dict) -> str | None:
    """A workload with `single_replica` in system.yaml, like a database: one replica with its
    own volume behind one Service. The only action allowed is bringing it back up."""
    if tool != "scale":
        what = "the single database replica" if target == system().database else "a single replica"
        return (f"{tool} is not allowed on {target} ({what}); the only {target} action is "
                "scale to 1 replica to bring it back up; anything else needs a human")
    if args.get("replicas") != 1:
        return (f"{target} can only be scaled to exactly 1 replica: each extra replica gets its own empty volume "
                "behind the same Service, which splits the data")
    return None


def make_action_tools(backend: Backend, key: str | None = None,
                      registry: NonceRegistry | None = None) -> dict[str, Callable[..., str]]:
    registry = registry or NonceRegistry()

    def guarded(tool: str, args: dict, token: str, run: Callable[[], str]) -> str:
        reason = check_limits(tool, args)
        if reason:
            return f"REFUSED: {reason}"
        try:
            verify(token, tool, args, key if key is not None else approval_key(), registry)
        except InvalidToken as exc:
            return f"REFUSED: approval token invalid ({exc}); actions need a fresh human approval"
        try:  # the token is used up now: a crash must still come back as one line, not a traceback
            return run()
        except subprocess.TimeoutExpired as exc:
            return f"error: {tool} failed: timed out after {exc.timeout:g} s; check the cluster before retrying"
        except Exception as exc:
            detail = " ".join(str(exc).split())[:300]
            return f"error: {tool} failed: {type(exc).__name__}: {detail}; check the cluster before retrying"

    def restart(deployment: str, approval_token: str = "") -> str:
        """Rollout-restart a workload. Requires a human approval token."""
        return guarded("restart", {"deployment": deployment}, approval_token, lambda: backend.restart(deployment))

    def rollback(deployment: str, revision: int, approval_token: str = "") -> str:
        """Roll a deployment back to a revision (0 = previous). Requires a human approval token."""
        args = {"deployment": deployment, "revision": revision}
        return guarded("rollback", args, approval_token, lambda: backend.rollback(deployment, revision))

    def scale(deployment: str, replicas: int, approval_token: str = "") -> str:
        """Scale a workload to 1-5 replicas{{single}}. Requires a human approval token."""
        args = {"deployment": deployment, "replicas": replicas}
        return guarded("scale", args, approval_token, lambda: backend.scale(deployment, replicas))

    protected = system().protected
    scale.__doc__ = fill(scale.__doc__, {"single": f" ({', '.join(protected)}: exactly 1)" if protected else ""})
    return {"restart": restart, "rollback": rollback, "scale": scale}
