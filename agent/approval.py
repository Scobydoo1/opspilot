"""Human approval for proposed actions.

interactive: print each valid proposed action and ask y/N. Only after the last
             answer, right before execution, mint a single-use approval token
             for each 'y'/'yes', so a slow reader cannot make an earlier
             approval expire. Blocked actions are shown but never asked.
no-action:   never asks, never approves (used by the eval).

Model-written text (the reason) is redacted and stripped of control characters
before it is printed; the y/N prompt itself names the action, built from the
validated tool and arguments, never from model text.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from agent.guardrails import printable, redact, validate_action
from mcp_server.tokens import DEFAULT_TTL_S, mint

MODES = ("interactive", "no-action")


@dataclass
class ApprovedAction:
    tool: str
    args: dict
    token: str
    reason: str = ""


def describe(action: dict) -> str:
    """`tool(k=v, ...)`, printable. The text a human approves."""
    if not isinstance(action, dict):
        return printable(repr(action))
    args = action.get("args") or {}
    args = ", ".join(f"{k}={v}" for k, v in args.items()) if isinstance(args, dict) else str(args)
    return printable(f"{action.get('tool')}({args})")


def discard_typeahead() -> None:
    """Throw away keys typed before the question and reset terminal attributes. Alert
    text is printed earlier in the session; if it ever drew a fake prompt, a 'y' typed
    there must not answer the real one."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return
        if os.name == "nt":
            import msvcrt
            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
        if sys.stdout is not None and sys.stdout.isatty():
            sys.stdout.write("\x1b[0m")
            sys.stdout.flush()
    except (OSError, ValueError, ImportError, AttributeError):
        pass


class ApprovalGate:
    def __init__(self, mode: str = "interactive", key: str | None = None, input_fn=None, print_fn=print,
                 ttl_s: int = DEFAULT_TTL_S):
        if mode not in MODES:
            raise ValueError(f"approval mode must be one of {MODES}, not {mode!r}")
        self.mode = mode
        self.key = key
        self.input_fn = input_fn or (lambda prompt: input(prompt))  # resolved at call time
        self.print_fn = print_fn
        self.ttl_s = ttl_s
        self.decisions: list[dict] = []

    def _decide(self, action: dict, decision: str) -> None:
        self.decisions.append({"tool": action.get("tool"), "args": action.get("args"), "decision": decision})

    def review(self, actions: list[dict]) -> list[ApprovedAction]:
        """Ask about every action, then mint the tokens for the approved ones.
        The caller executes the returned actions straight away."""
        yes: list[tuple[str, dict, str]] = []
        for action in actions or []:
            reason = validate_action(action)
            if reason:
                self.print_fn(f"BLOCKED {describe(action)}: {printable(reason)}")
                self._decide(action, f"blocked: {reason}")
                continue
            if self.mode == "no-action":
                self._decide(action, "skipped (no-action mode)")
                continue
            self.print_fn(f"\nProposed action: {describe(action)}\n"
                          f"  reason: {printable(redact(str(action.get('reason', ''))))}")
            if action.get("target"):  # read from the cluster by the runner, not written by the model
                self.print_fn(f"  target: {printable(redact(str(action['target'])))}")
            discard_typeahead()
            try:
                answer = self.input_fn(f"Approve {describe(action)}? [y/N] ")
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if str(answer).strip().lower() in ("y", "yes"):
                yes.append((action["tool"], dict(action["args"]), str(action.get("reason", ""))))
                self._decide(action, "approved")
            else:
                self.print_fn("  not approved; nothing will run")
                self._decide(action, "rejected")
        # every question is answered: mint now, so each token has its full TTL at execution
        return [ApprovedAction(tool, args, mint(tool, args, self.key or "", ttl_s=self.ttl_s), reason)
                for tool, args, reason in yes]
