"""Pick the backend from OPSPILOT_BACKEND (`sim` or `k8s`)."""

from __future__ import annotations

import os

from mcp_server.backends.base import Backend
from mcp_server.system import SystemConfigError, sample_only


def get_backend(name: str | None = None) -> Backend:
    name = name or os.environ.get("OPSPILOT_BACKEND", "sim")
    if name == "sim":
        if problem := sample_only("the simulator"):
            raise SystemConfigError(problem)
        from mcp_server.backends.sim import SimBackend

        return SimBackend()
    if name == "k8s":
        from mcp_server.backends.k8s import K8sBackend

        return K8sBackend.from_env()
    raise ValueError(f"unknown backend {name!r} (use sim or k8s)")
