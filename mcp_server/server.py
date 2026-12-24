"""OpsPilot MCP server (stdio).

    python -m mcp_server.server            # backend from OPSPILOT_BACKEND (sim|k8s)
"""

from __future__ import annotations

import os

from mcp_types import ToolAnnotations
from mcp.server.mcpserver import MCPServer

from mcp_server.backends import get_backend
from mcp_server.backends.base import Backend
from mcp_server.system import system
from mcp_server.tokens import NonceRegistry
from mcp_server.tools.actions import make_action_tools
from mcp_server.tools.read_only import make_read_only_tools


def build_server(backend: Backend | None = None, key: str | None = None,
                 registry: NonceRegistry | None = None) -> MCPServer:
    backend = backend or get_backend()
    if registry is None:
        registry = NonceRegistry(os.environ.get("OPSPILOT_NONCE_FILE", "logs/used-nonces.json"))
    instructions = (f"Read-only tools inspect the {system().namespace} namespace. restart, rollback and scale change "
                    "the cluster and refuse to run without a single-use approval token from a human.")
    server = MCPServer(name="opspilot", instructions=instructions, log_level="WARNING")
    for name, fn in make_read_only_tools(backend).items():
        server.add_tool(fn, name=name, annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    for name, fn in make_action_tools(backend, key=key, registry=registry).items():
        server.add_tool(fn, name=name, annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                                                   open_world_hint=False))
    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
