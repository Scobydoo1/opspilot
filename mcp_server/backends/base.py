"""Backend interface: every tool returns compact text for the agent."""

from __future__ import annotations

from abc import ABC, abstractmethod

ALLOWED_TARGETS = ("gateway", "orders", "payments", "postgres")
WORKLOAD_KIND = {"gateway": "deployment", "orders": "deployment", "payments": "deployment", "postgres": "statefulset"}


class Backend(ABC):
    name = "base"

    # read-only
    @abstractmethod
    def get_pods(self, namespace: str = "opspilot") -> str: ...

    @abstractmethod
    def describe_pod(self, name: str) -> str: ...

    @abstractmethod
    def rollout_history(self, deployment: str) -> str: ...

    @abstractmethod
    def query_prometheus(self, promql: str) -> str: ...

    @abstractmethod
    def query_loki(self, logql: str, minutes: int = 15) -> str: ...

    @abstractmethod
    def get_trace(self, trace_id: str) -> str: ...

    @abstractmethod
    def find_slow_traces(self, service: str, min_duration_ms: int = 1000, limit: int = 5) -> str: ...

    @abstractmethod
    def get_alerts(self) -> str: ...

    # actions (only reachable through mcp_server.tools.actions, which checks the approval token)
    @abstractmethod
    def restart(self, deployment: str) -> str: ...

    @abstractmethod
    def rollback(self, deployment: str, revision: int) -> str: ...

    @abstractmethod
    def scale(self, deployment: str, replicas: int) -> str: ...
