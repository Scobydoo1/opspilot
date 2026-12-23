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


TEMPO_SERVICE_PORT = 3100  # grafana/tempo 1.14.0 hard-codes this port in templates/service.yaml


def test_tempo_listens_on_the_port_its_service_exposes():
    # the chart's Service always forwards 3100 -> 3100; any other listen port leaves Tempo unreachable
    values = yaml.safe_load((OBS / "tempo.yaml").read_text(encoding="utf-8"))
    port = values["tempo"].get("server", {}).get("http_listen_port", TEMPO_SERVICE_PORT)
    assert port == TEMPO_SERVICE_PORT


def test_prometheus_does_not_offer_the_text_format_it_asks_for_wrongly():
    """Prometheus 3.1.0 repeats a parameter in its Accept header for PrometheusText1.0.0
    ("escaping=allow-utf-8;escaping=allow-utf-8"). Spring Framework 7 answers the whole request with 406,
    so every payments metric disappeared while the pod stayed ready."""
    chart = (ROOT / "deploy/helm/opspilot/templates/apps.yaml").read_text(encoding="utf-8")
    monitor = chart.split("kind: ServiceMonitor", 1)[1]
    protocols = re.search(r"^  scrapeProtocols: \[(.+)\]$", monitor, re.M).group(1).split(", ")
    assert "PrometheusText1.0.0" not in protocols
    assert protocols[0] == "OpenMetricsText1.0.0" and "PrometheusText0.0.4" in protocols


def test_tempo_collects_garbage_before_it_reaches_its_memory_limit():
    """The chart's 1024 MB Go memory ballast puts off garbage collection until about 2 GiB of heap: with
    a 512Mi limit Tempo was OOMKilled whenever it completed a block (22 times on the kind cluster)."""
    tempo = yaml.safe_load((OBS / "tempo.yaml").read_text(encoding="utf-8"))["tempo"]
    limit = int(tempo["resources"]["limits"]["memory"].removesuffix("Mi"))
    assert tempo["memBallastSizeMbs"] == 0
    env = {e["name"]: e["value"] for e in tempo["extraEnv"]}
    assert int(env["GOMEMLIMIT"].removesuffix("MiB")) <= 0.9 * limit
    # Without the ballast it still died at the end of a 30-minute block (the default), so blocks are short.
    assert tempo["ingester"]["max_block_duration"] == "5m"


def test_grafana_and_port_forward_reach_tempo_on_its_service_port():
    values = yaml.safe_load((OBS / "kube-prometheus-stack.yaml").read_text(encoding="utf-8"))
    tempo = next(d for d in values["grafana"]["additionalDataSources"] if d["type"] == "tempo")
    assert tempo["url"] == f"http://tempo.observability:{TEMPO_SERVICE_PORT}"
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert f"svc/tempo 3200:{TEMPO_SERVICE_PORT}" in makefile  # local 3200 keeps clear of Loki's 3100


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


# ------------------------------------------------------------------ webhook token (Alertmanager -> agent)
WEBHOOK_SECRET = "opspilot-webhook-token"


def _kps():
    return yaml.safe_load((OBS / "kube-prometheus-stack.yaml").read_text(encoding="utf-8"))


def test_alertmanager_sends_the_bearer_token_from_a_mounted_secret():
    values = _kps()
    assert WEBHOOK_SECRET in values["alertmanager"]["alertmanagerSpec"]["secrets"]
    (receiver,) = [r for r in values["alertmanager"]["config"]["receivers"] if r["name"] == "opspilot-agent"]
    (hook,) = receiver["webhook_configs"]
    auth = hook["http_config"]["authorization"]
    # the operator mounts spec.secrets at /etc/alertmanager/secrets/<name>/; the value is never in the repo
    assert auth == {"type": "Bearer", "credentials_file": f"/etc/alertmanager/secrets/{WEBHOOK_SECRET}/token"}


def _target(name: str) -> str:
    """The recipe of one Makefile target (its lines up to the next target)."""
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    m = re.search(rf"^{re.escape(name)}:.*\n((?:\t.*\n|\n)*)", text, re.M)
    assert m, name
    return m.group(0)


def test_make_observability_creates_the_token_secret_first():
    assert re.match(r"observability:\s*webhook-secret\b", _target("observability"))
    recipe = _target("webhook-secret")
    assert "agent.dotenv get OPSPILOT_WEBHOOK_TOKEN" in recipe
    assert "create secret generic $(WEBHOOK_SECRET) --from-file=token=/dev/stdin" in recipe  # not on the argv
    assert re.search(rf"^WEBHOOK_SECRET\s*:=\s*{WEBHOOK_SECRET}$", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M)
    assert "--dry-run=client -o yaml" in recipe and "apply -f -" in recipe and "exit 1" in recipe


def test_make_agent_listens_where_kind_can_reach_it():
    recipe = _target("agent")
    assert "--host" in recipe and "AGENT_WEBHOOK_HOST" in recipe


def test_terraform_creates_the_same_token_secret_before_the_chart():
    main = (ROOT / "deploy" / "terraform" / "main.tf").read_text(encoding="utf-8")
    block = re.search(r'resource "kubernetes_secret" "webhook_token" \{.*?\n\}', main, re.S).group(0)
    assert f'name      = "{WEBHOOK_SECRET}"' in block and "observability" in block
    assert "token = var.webhook_token" in block
    kps = re.search(r'resource "helm_release" "kube_prometheus_stack" \{.*?\n\}', main, re.S).group(0)
    assert "kubernetes_secret.webhook_token" in kps
    variables = (ROOT / "deploy" / "terraform" / "variables.tf").read_text(encoding="utf-8")
    var = re.search(r'variable "webhook_token" \{.*?\n\}', variables, re.S).group(0)
    assert "sensitive   = true" in var and "default" not in var


def test_env_example_documents_the_token_without_a_value():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^OPSPILOT_WEBHOOK_TOKEN=$", text, re.M)
    assert 'python -c "import secrets; print(secrets.token_urlsafe(32))"' in text


def test_make_uses_the_venv_python_when_it_exists():
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert re.search(r"^PY\s*\?=\s*\$\(if \$\(wildcard \.venv/bin/python\),\.venv/bin/python,python3\)$", text, re.M)
    # the venv itself is created by a separate bootstrap Python, not by the venv's own python
    assert "$(BOOTSTRAP_PY) -m venv .venv" in _target("venv") and "$(PY)" not in _target("venv")


@pytest.mark.parametrize("target", ["demo", "sim-demo"])
def test_make_demos_check_credentials_before_injecting(target):
    lines = [ln.strip() for ln in _target(target).splitlines()[1:] if ln.strip()]
    assert lines[0] == "$(PY) -m agent.cli check", lines
    assert any("chaos.cli" in ln for ln in lines[1:])


# ------------------------------------------------------------------ 5xx ratio is 0, not empty, without 5xx (L5)
def _rule_expr(alert: str) -> str:
    """The expr of one alert in the PrometheusRule template, with the Helm value filled in."""
    text = (CHART / "templates" / "prometheusrule.yaml").read_text(encoding="utf-8")
    m = re.search(rf"- alert: {alert}\n\s+expr: '([^']*)'", text)
    assert m, alert
    return re.sub(r"\{\{ \.Values\.alerts\.\w+ \}\}", "0.05", m.group(1))


def _balanced(expr: str) -> bool:
    depth = 0
    for ch in expr:
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth < 0:
            return False
    return depth == 0


def test_high_error_rate_is_zero_not_empty_when_there_are_no_5xx():
    expr = _rule_expr("HighErrorRate")
    five_xx = 'sum by (service) (rate(http_requests_total{namespace="opspilot",status=~"5.."}[2m]))'
    total = 'sum by (service) (rate(http_requests_total{namespace="opspilot"}[2m]))'
    assert expr == f"({five_xx} or {total} * 0) / {total} > 0.05"
    assert _balanced(expr)


def test_chaos_can_still_rewrite_the_high_error_rate_threshold():
    from chaos.executor import THRESHOLD_RE, rewrite_threshold

    expr = _rule_expr("HighErrorRate")
    assert THRESHOLD_RE.search(expr)
    rule = {"spec": {"groups": [{"rules": [{"alert": "HighErrorRate", "expr": expr}]}]}}
    assert rewrite_threshold(rule, "HighErrorRate", -1)
    new = rule["spec"]["groups"][0]["rules"][0]["expr"]
    assert new.endswith("> -1") and new[: -len("> -1")] == expr[: -len("> 0.05")]


@pytest.mark.parametrize("service", ["gateway", "orders", "payments"])
def test_dashboard_5xx_panel_shows_zero_without_5xx(service):
    import importlib.util

    spec = importlib.util.spec_from_file_location("dash_gen", OBS / "dashboards" / "generate.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    committed = json.loads((CHART / "dashboards" / f"{service}.json").read_text(encoding="utf-8"))
    assert committed == gen.dashboard(service)  # the committed JSON is what generate.py writes
    (panel,) = [p for p in committed["panels"] if p["title"] == "5xx ratio"]
    expr = panel["targets"][0]["expr"]
    sel = f'namespace="opspilot",service="{service}"'
    total = f"sum(rate(http_requests_total{{{sel}}}[2m]))"
    assert expr == f'(sum(rate(http_requests_total{{{sel},status=~"5.."}}[2m])) or {total} * 0) / {total}'
    assert _balanced(expr)


# ------------------------------------------------------------------ alert text: sim == k8s, runbooks (L6, P2)
def _rule_annotations() -> dict[str, dict[str, str]]:
    """alert -> {summary, description} as Prometheus templates, with the Helm threshold written {threshold}."""
    text = (CHART / "templates" / "prometheusrule.yaml").read_text(encoding="utf-8")
    out = {}
    for block in re.split(r"\n\s+- alert: ", text)[1:]:
        name = block.split("\n", 1)[0].strip()
        ann = {}
        for key in ("summary", "description"):
            line = re.search(rf"^\s+{key}: (.*)$", block, re.M).group(1)
            plain = re.fullmatch(r"\{\{ `([^`]*)` \| quote \}\}", line)
            with_thr = re.fullmatch(r'\{\{ printf "%s ([^"%]*)%v([^"%]*)" `([^`]*)` \.Values\.alerts\.\w+ \| quote \}\}',
                                    line)
            assert plain or with_thr, (name, key, line)
            ann[key] = plain.group(1) if plain else f"{with_thr.group(3)} {with_thr.group(1)}{{threshold}}{with_thr.group(2)}"
        out[name] = ann
    return out


def test_sim_and_cluster_alerts_use_the_same_text():
    from simcluster.observe import ALERT_TEXT

    rules = _rule_annotations()
    assert set(rules) == set(ALERT_TEXT)
    for name, (summary, description) in ALERT_TEXT.items():
        assert rules[name] == {"summary": summary, "description": description}, name


def test_threshold_alerts_state_their_threshold():
    rules = _rule_annotations()
    assert rules["HighErrorRate"]["description"].endswith("(threshold {threshold})")
    assert rules["HighLatencyP95"]["description"].endswith("(threshold {threshold}s)")


def test_sim_and_cluster_alerts_have_the_same_severity():
    from simcluster.observe import _SEVERITY

    text = (CHART / "templates" / "prometheusrule.yaml").read_text(encoding="utf-8")
    for block in re.split(r"\n\s+- alert: ", text)[1:]:
        name = block.split("\n", 1)[0].strip()
        assert re.search(r"severity: (\w+)", block).group(1) == _SEVERITY[name], name


def test_annotations_are_valid_yaml_after_helm_quote():
    """Helm's quote is Go %q: inner double quotes become \\" , which YAML reads back."""
    for name, ann in _rule_annotations().items():
        for value in ann.values():
            rendered = value.replace("{threshold}", "0.05")
            assert yaml.safe_load("k: " + json.dumps(rendered))["k"] == rendered


def test_runbook_url_only_when_a_base_url_is_set():
    values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
    assert values["alerts"]["runbookBaseUrl"] == ""  # no invented URL
    text = (CHART / "templates" / "prometheusrule.yaml").read_text(encoding="utf-8")
    blocks = re.split(r"\n\s+- alert: ", text)[1:]
    runbooks = (ROOT / "docs" / "runbooks.md").read_text(encoding="utf-8")
    for block in blocks:
        name = block.split("\n", 1)[0].strip()
        m = re.search(r"\{\{- with \$\.Values\.alerts\.runbookBaseUrl \}\}\n\s+runbook_url: "
                      r"\{\{ printf \"%s#([a-z0-9]+)\" \. \| quote \}\}\n\s+\{\{- end \}\}", block)
        assert m, name
        assert m.group(1) == name.lower() and re.search(rf"^## {name}$", runbooks, re.M), name


def test_runbooks_name_no_incident_and_no_fix():
    runbooks = (ROOT / "docs" / "runbooks.md").read_text(encoding="utf-8")
    assert not re.search(r"INC-\d+", runbooks)
    for word in ("rollback", "roll back", "rollout undo", "scale ", "restart the", "kubectl rollout restart"):
        assert word not in runbooks.lower(), word


# ------------------------------------------------------------------ docs and make journeys (U3, U7)
def test_no_file_mentions_a_webhook_url_variable_nothing_reads():
    name = "ALERT_WEBHOOK" + "_URL"
    skip = {".venv", ".git", "node_modules", "results", "logs", "target", ".sim", ".chaos", "__pycache__"}
    hits = []
    for path in ROOT.rglob("*"):
        if path.is_file() and not skip & set(path.relative_to(ROOT).parts) and path.suffix in (
                ".md", ".py", ".yaml", ".yml", ".tf", ".example", ".json", ".toml", "") and path.stat().st_size < 2e6:
            if name in path.read_text(encoding="utf-8", errors="ignore"):
                hits.append(str(path.relative_to(ROOT)))
    assert hits == []


def test_make_sim_demo_scripted_needs_no_credentials():
    recipe = _target("sim-demo-scripted")
    assert "agent.cli check" not in recipe
    assert "--backend sim --from-sim --scripted tests/fixtures/scripted_inc02.json" in recipe
    assert "chaos.cli --backend sim run INC-02" in recipe
    phony = re.search(r"^\.PHONY:((?:.*\\\n)*.*)$", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M).group(1)
    assert "sim-demo-scripted" in phony.split()
    assert "make sim-demo-scripted" in (ROOT / "README.md").read_text(encoding="utf-8")


# ------------------------------------------------------------------ supply chain (S9)
def test_dependabot_watches_every_ecosystem_weekly():
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert config["version"] == 2
    seen = {(u["package-ecosystem"], u["directory"]) for u in config["updates"]}
    assert {("pip", "/"), ("pip", "/services/gateway"), ("pip", "/services/orders"),
            ("maven", "/services/payments"), ("github-actions", "/"),
            ("docker", "/services/gateway"), ("docker", "/services/orders"), ("docker", "/services/payments")} <= seen
    assert all(u["schedule"]["interval"] == "weekly" for u in config["updates"])


# ------------------------------------------------------------------ INC-17: the container limit is hit first (L7)
def _bytes(quantity: str) -> int:
    units = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "k": 2**10, "m": 2**20, "g": 2**30}
    m = re.fullmatch(r"(\d+)([A-Za-z]*)", quantity)
    return int(m.group(1)) * units.get(m.group(2), 1)


def test_payments_direct_memory_cap_is_above_its_container_limit():
    entry = json.loads(next(ln for ln in (ROOT / "services" / "payments" / "Dockerfile").read_text(
        encoding="utf-8").splitlines() if ln.startswith("ENTRYPOINT "))[len("ENTRYPOINT "):])
    (flag,) = [a for a in entry if a.startswith("-XX:MaxDirectMemorySize=")]
    values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
    limit = values["apps"]["payments"]["resources"]["limits"]["memory"]
    assert _bytes(flag.split("=", 1)[1]) > _bytes(limit)  # the kernel OOM-kills before the JVM refuses
    assert entry.index(flag) < entry.index("-jar")


def test_incidents_md_notes_that_inc17_oomkill_is_unconfirmed():
    text = (ROOT / "docs" / "incidents.md").read_text(encoding="utf-8")
    note = next(ln for ln in text.splitlines() if ln.startswith("- INC-17"))
    assert "OOMKilled" in note and "first cluster run" in note


# ------------------------------------------------------------------ workload hardening one-liners (S10)
@pytest.mark.parametrize("template", ["apps.yaml", "postgres.yaml", "trafficgen.yaml"])
def test_pods_get_no_service_account_token_and_the_default_seccomp_profile(template):
    text = (CHART / "templates" / template).read_text(encoding="utf-8")
    pod_specs = re.findall(r"\n  template:\n    metadata:\n(?:      .*\n)+    spec:\n((?:      .*\n){2}(?:        .*\n)+)", text)
    assert pod_specs, template
    for head in pod_specs:  # automount off, then the pod securityContext, which sets the RuntimeDefault profile
        assert head.startswith("      automountServiceAccountToken: false\n      securityContext:\n"), head
        assert "        seccompProfile:\n          type: RuntimeDefault\n" in head, head


# ------------------------------------------------------------------ only OpsPilot's alerts reach the agent (P1)
def test_every_opspilot_rule_carries_the_opspilot_label():
    text = (CHART / "templates" / "prometheusrule.yaml").read_text(encoding="utf-8")
    blocks = re.split(r"\n\s+- alert: ", text)[1:]
    assert blocks
    for block in blocks:
        labels = re.search(r"\n\s+labels:\n((?:\s{12}\w+: .*\n)+)", block).group(1)
        assert 'opspilot: "true"' in labels, block.split("\n", 1)[0]


def test_alertmanager_routes_only_opspilot_rules_to_the_agent():
    (route,) = [r for r in _kps()["alertmanager"]["config"]["route"]["routes"] if r["receiver"] == "opspilot-agent"]
    assert set(route["matchers"]) == {'namespace="opspilot"', 'opspilot="true"'}


def test_sim_alerts_carry_the_opspilot_label():
    from simcluster import observe
    from simcluster.ops import apply_op
    from simcluster.state import baseline

    state = baseline("dev")
    apply_op(state, {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    alerts = observe.firing_alerts(state)
    assert alerts and all(a["labels"]["opspilot"] == "true" for a in alerts)
