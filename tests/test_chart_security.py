"""Security settings of the Helm chart and of the chaos k6 Job (read as text: no helm needed).

Checked on the kind cluster on 2026-12-22: with these policies the smoke test,
the traffic generator, Prometheus scrapes and traces to Tempo work, while
trafficgen -> orders/payments, gateway -> postgres/payments and gateway -> the
internet time out."""

import re
from pathlib import Path

import pytest
import yaml

from chaos.executor import KubectlExecutor

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "deploy" / "helm" / "opspilot" / "templates"
VALUES = yaml.safe_load((ROOT / "deploy" / "helm" / "opspilot" / "values.yaml").read_text(encoding="utf-8"))
POLICIES = (TEMPLATES / "networkpolicy.yaml").read_text(encoding="utf-8")


def _policy(name: str) -> str:
    """The text of one NetworkPolicy document in networkpolicy.yaml."""
    for doc in POLICIES.split("\n---\n"):
        if re.search(rf"^  name: {re.escape(name)}$", doc, re.M):
            return doc
    raise AssertionError(f"no NetworkPolicy {name}")


def test_network_policies_are_on_by_default():
    assert VALUES["networkPolicy"]["enabled"] is True
    assert VALUES["networkPolicy"]["monitoringNamespace"] == "observability"


def test_default_policy_denies_all_ingress_and_egress():
    doc = _policy("default-deny")
    assert "podSelector: {}" in doc and "policyTypes: [Ingress, Egress]" in doc
    assert "ingress:" not in doc and "egress:" not in doc


def test_postgres_accepts_only_orders_and_payments():
    doc = _policy("postgres")
    assert "values: [orders, payments]" in doc and "namespaceSelector" not in doc
    assert doc.count("port: 5432") == 1


def test_payments_accepts_only_orders_and_prometheus():
    ingress = _policy("payments").split("  egress:")[0]
    assert re.findall(r"app: (\w+)", ingress) == ["payments", "orders"]  # its own selector, then the one client
    assert "kubernetes.io/metadata.name: {{ $mon }}" in ingress


def test_gateway_is_the_only_entry_point_for_load():
    assert "values: [trafficgen, k6-load, k6-baseline]" in _policy("gateway")
    clients = _policy("load-clients")
    assert re.findall(r"app: (\w+)", clients) == ["gateway"]


@pytest.mark.parametrize("template", ["apps.yaml", "postgres.yaml", "trafficgen.yaml"])
def test_every_container_has_a_read_only_root_filesystem_and_no_privilege_escalation(template):
    text = (TEMPLATES / template).read_text(encoding="utf-8")
    containers = text.count("containers:")
    assert containers >= 1
    assert text.count("readOnlyRootFilesystem: true") == containers
    assert text.count("allowPrivilegeEscalation: false") == containers and text.count('drop: ["ALL"]') == containers
    assert "runAsNonRoot: true" in text


def test_postgres_runs_as_the_postgres_user_not_root():
    text = (TEMPLATES / "postgres.yaml").read_text(encoding="utf-8")
    assert "runAsUser: 999" in text and "fsGroup: 999" in text
    assert "mountPath: /var/run/postgresql" in text  # the socket dir is writable with a read-only root


def test_scraped_services_cannot_overwrite_target_labels():
    text = (TEMPLATES / "apps.yaml").read_text(encoding="utf-8")
    assert "honorLabels: false" in text and "honorLabels: true" not in text


def test_chaos_k6_job_is_locked_down():
    spec = KubectlExecutor().job_manifest(80)["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    assert spec["securityContext"]["runAsNonRoot"] is True
    assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    c = spec["containers"][0]["securityContext"]
    assert c == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}


def test_make_up_forces_conflicts_only_on_helm_4():
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "HELM_FORCE := $(shell helm version --short 2>/dev/null | grep -q '^v4' && echo --force-conflicts)" in make
    assert "upgrade --install opspilot deploy/helm/opspilot -n $(NS) $(HELM_FORCE)" in make


# ------------------------------------------------------------------ observability write paths (audit M2)
OBS_POLICIES = (TEMPLATES / "networkpolicy-observability.yaml").read_text(encoding="utf-8")


def _obs_policy(name: str) -> str:
    for doc in OBS_POLICIES.split("\n---\n"):
        if re.search(rf"^  name: {re.escape(name)}$", doc, re.M):
            return doc
    raise AssertionError(f"no NetworkPolicy {name}")


def test_observability_policies_are_on_and_live_in_the_monitoring_namespace():
    assert VALUES["networkPolicy"]["observability"] is True
    assert OBS_POLICIES.count("namespace: {{ $mon }}") == 3


def test_only_prometheus_and_grafana_reach_the_alertmanager_api():
    doc = _obs_policy("opspilot-alertmanager")
    api = doc.split("port: 9093")[0]
    assert "values: [prometheus, grafana]" in api and "namespaceSelector" not in doc


def test_only_promtail_grafana_and_prometheus_reach_loki():
    assert "values: [promtail, grafana, prometheus]" in _obs_policy("opspilot-loki")


def test_only_the_three_services_send_spans_to_tempo():
    doc = _obs_policy("opspilot-tempo")
    otlp, http = doc.split("    # Grafana queries")
    assert "values: [gateway, orders, payments]" in otlp and "port: 4317" in otlp
    assert "kubernetes.io/metadata.name: {{ $ns }}" in otlp
    assert "4317" not in http and "4318" not in http and "otlpPort" not in http


def test_app_metrics_are_scraped_only_by_the_prometheus_pod():
    for name in ("gateway", "orders", "payments"):
        ingress = _policy(name).split("  egress:")[0]
        assert "app.kubernetes.io/name: prometheus" in ingress, name


def test_compose_publishes_the_services_on_loopback_only():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, svc in compose["services"].items():
        for port in svc.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), (name, port)
