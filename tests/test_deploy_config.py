"""Static checks of the Dockerfiles, chart, observability values and CI that
the cluster run depends on (nothing here needs docker, helm or a network)."""

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
OBS = ROOT / "deploy" / "observability"
CHART = ROOT / "deploy" / "helm" / "opspilot"


def _cmd(dockerfile: Path) -> list[str]:
    line = next(ln for ln in dockerfile.read_text(encoding="utf-8").splitlines() if ln.startswith("CMD "))
    return json.loads(line[len("CMD "):])


@pytest.mark.parametrize("service", ["gateway", "orders"])
def test_uvicorn_writes_no_plain_text_access_lines(service):
    # the app writes its own JSON access line; uvicorn's would break "one JSON object per line"
    assert "--no-access-log" in _cmd(ROOT / "services" / service / "Dockerfile")


def test_tempo_serves_http_on_3200():
    values = yaml.safe_load((OBS / "tempo.yaml").read_text(encoding="utf-8"))
    assert values["tempo"]["server"]["http_listen_port"] == 3200


def _loki_trace_regex() -> re.Pattern:
    values = yaml.safe_load((OBS / "kube-prometheus-stack.yaml").read_text(encoding="utf-8"))
    loki = next(d for d in values["grafana"]["additionalDataSources"] if d["type"] == "loki")
    (field,) = [f for f in loki["jsonData"]["derivedFields"] if f["name"] == "trace_id"]
    return re.compile(field["matcherRegex"])


@pytest.mark.parametrize("line", [
    json.dumps({"msg": "request", "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"}),  # Python json.dumps: ": "
    '{"msg":"request","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736"}',              # Java Jackson: ":"
])
def test_loki_derived_field_finds_the_trace_id_in_both_log_formats(line):
    m = _loki_trace_regex().search(line)
    assert m and m.group(1) == "4bf92f3577b34da6a3ce929d0e0e4736"


def test_app_probes_time_out_after_3s():
    values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
    assert values["probes"]["timeoutSeconds"] == 3
    apps = (CHART / "templates" / "apps.yaml").read_text(encoding="utf-8")
    probes = re.findall(r"^ {10}(startupProbe|livenessProbe|readinessProbe):\n((?: {12}.*\n)+)", apps, re.M)
    assert sorted(name for name, _ in probes) == ["livenessProbe", "readinessProbe", "startupProbe"]
    for name, body in probes:
        assert "timeoutSeconds: {{ $.Values.probes.timeoutSeconds }}" in body, name


# ------------------------------------------------------------------ CI
@pytest.fixture(scope="module")
def ci():
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))


def test_ci_token_is_read_only_by_default(ci):
    assert ci["permissions"] == {"contents": "read"}
    assert ci["jobs"]["images"]["permissions"] == {"contents": "read", "packages": "write"}
    assert ci["jobs"]["bump-gitops"]["permissions"] == {"contents": "write"}


def test_ci_gitops_bumps_never_run_at_the_same_time(ci):
    conc = ci["jobs"]["bump-gitops"]["concurrency"]
    assert conc["group"] and conc["cancel-in-progress"] is False


def _helm_script(ci) -> str:
    return "\n".join(s.get("run", "") for s in ci["jobs"]["helm"]["steps"])


def test_ci_renders_the_chart_with_its_secret(ci):
    script = _helm_script(ci)
    assert re.search(r"helm template opspilot deploy/helm/opspilot .*-f deploy/helm/opspilot/values-dev.yaml"
                     r".*--set secret.create=true", script)
    for key in ("postgresPassword", "ordersPassword", "paymentsPassword"):
        assert f"--set secret.{key}=" in script


@pytest.mark.parametrize("chart,version_var,values", [
    ("prometheus-community/kube-prometheus-stack", "KPS_VERSION", "kube-prometheus-stack.yaml"),
    ("grafana/loki", "LOKI_VERSION", "loki.yaml"),
    ("grafana/promtail", "PROMTAIL_VERSION", "promtail.yaml"),
    ("grafana/tempo", "TEMPO_VERSION", "tempo.yaml"),
])
def test_ci_renders_the_observability_charts_at_the_pinned_versions(ci, chart, version_var, values):
    script = " ".join(_helm_script(ci).replace("\\\n", " ").split())
    assert re.search(rf"helm template \S+ {re.escape(chart)} --version \"\$\(pin {version_var}\)\" "
                     rf"-n observability -f deploy/observability/{re.escape(values)}", script), chart
    # pin() reads the version from the Makefile, the single place the versions are set for make
    assert re.search(rf"^{version_var}\s*\?=\s*\S+", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M)
