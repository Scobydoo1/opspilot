"""Synchronous facade over the MCP client.

The agent loop is synchronous; the MCP SDK is async. MCPTools runs one MCP
client session in a background thread (the session's context is entered and
left inside one task, as anyio requires) and forwards calls to it.

    with MCPTools.stdio() as tools:          # spawns `python -m mcp_server.server`
    with MCPTools.inprocess(backend) as tools:  # same server object, no subprocess (tests, eval)
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import sys
import threading

from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

CALL_TIMEOUT_S = 120

# What the MCP server and the kubectl it runs need. Everything else (ANTHROPIC_API_KEY,
# the webhook token, cloud or GitHub tokens) stays in the agent process. The MCP SDK
# adds its own safe defaults (PATH, HOME, SYSTEMROOT, TEMP, ...) on top.
_CHILD_ENV_NAMES = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
                    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL",
                    "KUBECONFIG", "KUBE_CONTEXT", "IMAGE_TAG", "TOOL_MAX_CHARS", "VIRTUAL_ENV",
                    "PROMETHEUS_URL", "LOKI_URL", "TEMPO_URL", "ALERTMANAGER_URL",
                    "OPSPILOT_BACKEND", "OPSPILOT_SYSTEM", "OPSPILOT_NAMESPACE", "OPSPILOT_AGENT_CONTEXT", "OPSPILOT_APPROVAL_KEY",
                    "OPSPILOT_SIM_STATE", "OPSPILOT_NONCE_FILE",
                    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"}


def child_environment(environ=None) -> dict[str, str]:
    """The allowlisted part of the environment for the MCP server child: the names
    above and nothing else (no ANTHROPIC_API_KEY, webhook token, DATABASE_URL, ...)."""
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items() if k in _CHILD_ENV_NAMES}


class MCPTools:
    def __init__(self, target):
        self._target = target
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._schemas: list[dict] | None = None

    # -- constructors -------------------------------------------------------------
    @classmethod
    def inprocess(cls, backend=None, key: str | None = None, registry=None) -> "MCPTools":
        from mcp_server.server import build_server
        from mcp_server.tokens import NonceRegistry

        return cls(build_server(backend, key=key, registry=registry or NonceRegistry()))

    @classmethod
    def stdio(cls, env: dict | None = None) -> "MCPTools":
        child_env = {**child_environment(), **(env or {})}
        return cls(StdioServerParameters(command=sys.executable, args=["-m", "mcp_server.server"], env=child_env,
                                         cwd=os.getcwd()))

    # -- lifecycle ----------------------------------------------------------------
    def __enter__(self) -> "MCPTools":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="mcp-client", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=60)
        if self._error is not None:
            raise RuntimeError(f"could not connect to the MCP server: {self._error}") from self._error
        if not self._ready.is_set():
            raise RuntimeError("timed out connecting to the MCP server")

    def close(self) -> None:
        if self._loop is not None and self._queue is not None and self._thread and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
            self._thread.join(timeout=10)

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except BaseException as exc:  # surfaced to the caller of start()
            self._error = exc
            self._ready.set()

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        async with Client(self._target) as client:
            self._ready.set()
            while True:
                item = await self._queue.get()
                if item is None:
                    return
                fn, future = item
                try:
                    future.set_result(await fn(client))
                except BaseException as exc:
                    future.set_exception(exc)

    def _submit(self, fn):
        if self._loop is None or self._queue is None:
            raise RuntimeError("MCPTools is not started")
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._loop.call_soon_threadsafe(self._queue.put_nowait, (fn, future))
        return future.result(timeout=CALL_TIMEOUT_S)

    # -- tools --------------------------------------------------------------------
    def schemas(self) -> list[dict]:
        if self._schemas is None:
            async def list_all(client):
                tools, cursor = [], None
                while True:
                    page = await client.list_tools(cursor=cursor)
                    tools.extend(page.tools)
                    cursor = getattr(page, "next_cursor", None)
                    if not cursor:
                        return tools

            self._schemas = [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                             for t in self._submit(list_all)]
        return self._schemas

    def call(self, name: str, args: dict) -> str:
        async def run(client):
            return await client.call_tool(name, args)

        result = self._submit(run)
        parts = [getattr(c, "text", "") for c in (result.content or []) if getattr(c, "type", "") == "text"]
        text = "\n".join(p for p in parts if p) or "(no output)"
        return f"error: {text}" if result.is_error and not text.startswith("error") else text
