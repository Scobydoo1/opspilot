"""LLM clients with one method: create(system, messages, tools) -> response.

AnthropicLLM calls the Messages API (adaptive thinking, effort from
LLM_EFFORT, tool_choice auto, top-level prompt caching, server-side refusal
fallback where the model supports it). Its preflight() makes one cheap call
(models.retrieve for the configured model) so a missing login or key shows up
before a fault is injected or an alert is awaited. ScriptedLLM replays canned
responses for tests and the offline demo.
"""

from __future__ import annotations

import copy
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

DEFAULT_MODEL = "claude-haiku-5-5"  # the cheapest; a bigger model is an explicit LLM_MODEL or --model
DEFAULT_EVAL_MODEL = "claude-haiku-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# models that accept the server-side `fallbacks: "default"` parameter (Haiku 5.5 does not)
SERVER_FALLBACK_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-fable-5-1",
                          "claude-fable-5-2")
CREDENTIALS_HINT = "run `ant auth login` or set ANTHROPIC_API_KEY in .env"


class CredentialsError(RuntimeError):
    """The Claude API cannot be used with the configured credentials or model."""


def api_error_line(model: str, exc: BaseException, what: str = "Claude credentials check failed") -> str:
    """One redacted line saying what failed and what to do."""
    from agent.guardrails import redact

    detail = redact(" ".join(str(exc).split()))[:200]
    hint = (f"model {model!r} was not found; check LLM_MODEL / EVAL_MODEL in .env"
            if type(exc).__name__ == "NotFoundError" else CREDENTIALS_HINT)
    return f"{what} for {model} ({type(exc).__name__}: {detail}): {hint}"


def is_api_error(exc: BaseException) -> bool:
    """An error raised by the Anthropic SDK, or its "no credentials" TypeError."""
    return (type(exc).__module__.split(".")[0] == "anthropic"
            or (isinstance(exc, TypeError) and "authentication" in str(exc).lower()))


class AnthropicLLM:
    def __init__(self, model: str | None = None, effort: str | None = None, max_tokens: int = 16000,
                 client=None, fallbacks: bool | None = None):
        self.model = model or os.environ.get("LLM_MODEL", DEFAULT_MODEL)
        self.effort = effort or os.environ.get("LLM_EFFORT", "medium")
        self.max_tokens = max_tokens
        self.fallbacks = self.model in SERVER_FALLBACK_MODELS if fallbacks is None else fallbacks
        if client is None:
            import anthropic  # imported lazily so tests and the sim demo need no credentials

            client = anthropic.Anthropic(max_retries=4)
        self.client = client

    def preflight(self) -> None:
        """One cheap, free call that proves the credentials and the model work:
        models.retrieve for the configured model. Raises CredentialsError."""
        client = self.client.with_options(max_retries=1, timeout=30) if hasattr(self.client, "with_options") \
            else self.client
        try:
            client.models.retrieve(self.model)
        except Exception as exc:
            raise CredentialsError(api_error_line(self.model, exc)) from exc

    def create(self, system: str, messages: list, tools: list):
        kwargs = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            tool_choice={"type": "auto"},
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},
        )
        if self.fallbacks:
            return self.client.beta.messages.create(**kwargs, betas=[FALLBACK_BETA], fallbacks="default")
        return self.client.beta.messages.create(**kwargs)


# ------------------------------------------------------------------ scripted
def text(value: str) -> dict:
    return {"type": "text", "text": value}


def tool_use(name: str, input: dict, id: str | None = None) -> dict:
    return {"type": "tool_use", "id": id, "name": name, "input": input}


def _block(spec: dict) -> SimpleNamespace:
    spec = dict(spec)
    if spec.get("type") == "tool_use" and not spec.get("id"):
        spec["id"] = "toolu_" + uuid.uuid4().hex[:20]
    return SimpleNamespace(**spec)


class ScriptedLLM:
    """steps: a list of responses (each a list of block dicts), or a callable
    messages -> blocks used for every turn. `model` is the requested model;
    `served_model` (default: the same) is what each response reports, like the
    API's `response.model` after a server-side fallback."""

    def __init__(self, steps, model: str = "scripted", stop_reason: str | None = None,
                 usage: dict | None = None, served_model: str | None = None):
        self.steps = steps
        self.model = model
        self.served_model = served_model or model
        self.stop_reason = stop_reason
        self.usage = usage or {"input_tokens": 1200, "output_tokens": 150, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0}
        self.calls: list[dict] = []
        self._i = 0

    @classmethod
    def from_file(cls, path: str | os.PathLike, **kw) -> "ScriptedLLM":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")), **kw)

    def create(self, system: str, messages: list, tools: list):
        self.calls.append({"system": system, "messages": copy.deepcopy(_plain(messages)), "tools": copy.deepcopy(tools)})
        if callable(self.steps):
            specs = self.steps(messages)
        elif self._i < len(self.steps):
            specs = self.steps[self._i]
        else:
            specs = [text("(script finished)")]
        self._i += 1
        blocks = [_block(s) for s in specs]
        stop = self.stop_reason or ("tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn")
        return SimpleNamespace(id=f"msg_{uuid.uuid4().hex[:12]}", model=self.served_model, content=blocks,
                               stop_reason=stop, usage=SimpleNamespace(**self.usage))


def _plain(obj):
    if isinstance(obj, SimpleNamespace):
        return {k: _plain(v) for k, v in vars(obj).items()}
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return obj


def block_to_dict(block) -> dict:
    return _plain(block)
