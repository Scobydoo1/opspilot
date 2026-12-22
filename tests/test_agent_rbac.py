"""Least privilege for the agent's own Kubernetes credentials.

The approval token decides *whether* an action runs; this decides what the
agent's kubectl could do at all, even if that check had a bug: read pods,
events, ReplicaSets and rollout history in opspilot, list pods in observability,
and patch/scale the OpsPilot workloads. No Secrets, no delete, no exec, nothing
in other namespaces."""

import re
from pathlib import Path

import yaml

from mcp_server.backends.k8s import K8sBackend

ROOT = Path(__file__).resolve().parents[1]
RBAC = (ROOT / "deploy" / "helm" / "opspilot" / "templates" / "agent-rbac.yaml").read_text(encoding="utf-8")
VALUES = yaml.safe_load((ROOT / "deploy" / "helm" / "opspilot" / "values.yaml").read_text(encoding="utf-8"))


def test_mcp_server_uses_the_agent_context_when_set(monkeypatch):
    monkeypatch.setenv("KUBE_CONTEXT", "kind-opspilot")
    monkeypatch.setenv("OPSPILOT_AGENT_CONTEXT", "opspilot-agent")
    assert K8sBackend.from_env().context == "opspilot-agent"
    monkeypatch.delenv("OPSPILOT_AGENT_CONTEXT")
    assert K8sBackend.from_env().context == "kind-opspilot"  # unchanged default


def test_agent_rbac_is_on_by_default_with_a_token_that_is_never_mounted():
    assert VALUES["agentRbac"]["enabled"] is True
    assert "kind: ServiceAccount" in RBAC and "automountServiceAccountToken: false" in RBAC


def _rules() -> list[str]:
    return re.findall(r"- apiGroups: \[[^\]]*\]\n\s+resources: \[([^\]]*)\]\n\s+verbs: \[([^\]]*)\]", RBAC)


def test_agent_can_never_read_secrets_delete_exec_or_create():
    assert len(_rules()) == 6
    for resources, verbs in _rules():
        assert "secrets" not in resources and "configmaps" not in resources, resources
        assert not set(re.split(r",\s*", verbs)) & {"delete", "deletecollection", "create", "escalate", "bind", "impersonate", '"*"'}, verbs
        assert "pods/exec" not in resources and "pods/portforward" not in resources and "*" not in resources


def test_only_the_workloads_and_their_scale_can_be_changed():
    writes = [(r, v) for r, v in _rules() if "patch" in v or "update" in v]
    assert writes == [("deployments, statefulsets, deployments/scale, statefulsets/scale", "get, patch, update")]


def test_observability_access_is_listing_pods_only():
    obs = RBAC.split("namespace: {{ .Values.agentRbac.observabilityNamespace }}")[1].split("---")[0]
    assert re.findall(r"resources: \[([^\]]*)\]\n\s+verbs: \[([^\]]*)\]", obs) == [("pods", "get, list")]


def test_make_up_creates_the_observability_namespace_before_the_chart():
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    secrets = make.split("\nsecrets:")[1].split("\n\n")[0]
    assert "create namespace $(OBS_NS)" in secrets
    assert re.search(r"^up: .*\bsecrets\b", make, re.M)


def test_windows_setup_creates_the_observability_namespace_before_helm():
    setup = (ROOT / "docs" / "setup.md").read_text(encoding="utf-8").split("### 4.6")[1]
    assert setup.index("kubectl create namespace observability") < setup.index("helm upgrade --install opspilot")
