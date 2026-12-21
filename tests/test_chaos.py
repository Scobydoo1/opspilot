import json
import subprocess

import pytest

from chaos import cli
from chaos.executor import ChaosError, KubectlExecutor, SimExecutor
from chaos.scenarios import ALLOWED_OPS, list_scenarios, load_scenario
from simcluster import observe
from simcluster.state import baseline, spec_view

SCENARIOS = list_scenarios()
IDS = [s.id for s in SCENARIOS]


def test_thirty_scenarios_with_allowed_ops():
    assert IDS == [f"INC-{i:02d}" for i in range(1, 31)]
    for s in SCENARIOS:
        assert s.title and s.inject and s.restore and s.expected_alerts
        for op in s.inject + s.restore:
            assert op["op"] in ALLOWED_OPS, (s.id, op)


def test_good_tag_is_expanded():
    s = load_scenario("INC-02", good_tag="v1.2.3")
    assert s.restore == [{"op": "set_image", "target": "orders", "tag": "v1.2.3"}]


@pytest.mark.parametrize("sid", IDS)
def test_dry_run_emits_namespaced_kubectl(sid):
    ex = KubectlExecutor(dry_run=True)
    s = load_scenario(sid)
    for op in s.inject + s.restore:
        ex.apply(op)
    assert ex.commands
    for argv in ex.commands:
        assert argv[0] == "kubectl"
        assert "-n" in argv and argv[argv.index("-n") + 1] == "opspilot"
        assert "delete" not in argv or argv[argv.index("delete") + 1] in ("secret", "job", "configmap")
        assert "namespace" not in argv


@pytest.mark.parametrize("sid", IDS)
def test_sim_run_fires_expected_alerts_and_restore_is_clean(sim_store, sid):
    s = load_scenario(sid)
    ex = SimExecutor(sim_store)
    base = spec_view(sim_store.load())

    for op in s.inject:
        ex.apply(op)
    state = sim_store.load()
    firing = {a["labels"]["alertname"] for a in observe.firing_alerts(state)}
    assert set(s.expected_alerts) <= firing, (sid, firing)
    once = spec_view(state)

    for op in s.inject:  # run twice == run once
        ex.apply(op)
    assert spec_view(sim_store.load()) == once

    for _ in range(2):  # restore twice == baseline
        for op in s.restore:
            ex.apply(op)
        state = sim_store.load()
        assert observe.is_healthy(state), sid
        assert spec_view(state) == base, sid


class FakeRunner:
    """Records kubectl calls; answers the few `get` calls the executor makes."""

    def __init__(self, secret_exists=True):
        self.calls = []
        self.secret_exists = secret_exists
        self.rule = {
            "apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule",
            "metadata": {"name": "opspilot-alerts", "namespace": "opspilot", "resourceVersion": "7"},
            "spec": {"groups": [{"name": "opspilot.rules", "rules": [
                {"alert": "HighErrorRate", "expr": "sum(a) / sum(b) > 0.05"},
                {"alert": "HighLatencyP95", "expr": "histogram_quantile(0.95, x) > 1"},
            ]}]},
        }

    def __call__(self, argv, input=None, capture_output=True, text=True, check=False):
        self.calls.append((argv, input))
        out, rc = "", 0
        if "get" in argv and "prometheusrule" in argv:
            out = json.dumps(self.rule)
        elif "get" in argv and "secret" in argv:
            if self.secret_exists:
                out = json.dumps({"apiVersion": "v1", "kind": "Secret",
                                  "metadata": {"name": "db-credentials", "namespace": "opspilot", "uid": "u1",
                                               "resourceVersion": "3", "creationTimestamp": "x"},
                                  "data": {"orders-password": "b3Jk"}})
            else:
                rc = 1
        elif "get" in argv and "deployment/orders" in argv:
            out = "ghcr.io/me/opspilot-orders:abc123"
        return subprocess.CompletedProcess(argv, rc, out, "")


def test_set_image_keeps_live_repository():
    runner = FakeRunner()
    KubectlExecutor(runner=runner).apply({"op": "set_image", "target": "orders", "tag": "1.1.0"})
    argv = runner.calls[-1][0]
    assert argv[-3:] == ["image", "deployment/orders", "orders=ghcr.io/me/opspilot-orders:1.1.0"]


def test_threshold_rewrite_replaces_trailing_number():
    runner = FakeRunner()
    KubectlExecutor(runner=runner).apply({"op": "set_alert_threshold", "alert": "HighErrorRate", "value": -1})
    argv, stdin = runner.calls[-1]
    assert "replace" in argv
    rule = json.loads(stdin)
    exprs = {r["alert"]: r["expr"] for r in rule["spec"]["groups"][0]["rules"]}
    assert exprs["HighErrorRate"] == "sum(a) / sum(b) > -1"
    assert exprs["HighLatencyP95"] == "histogram_quantile(0.95, x) > 1"
    assert "resourceVersion" not in rule["metadata"]


def test_secret_is_backed_up_before_delete_and_restored(tmp_path):
    runner = FakeRunner()
    ex = KubectlExecutor(runner=runner, backup_dir=tmp_path)
    ex.apply({"op": "delete_secret", "name": "db-credentials"})
    assert any("delete" in argv and "secret" in argv for argv, _ in runner.calls)
    backup = json.loads((tmp_path / "secret-db-credentials.json").read_text())
    assert "uid" not in backup["metadata"] and backup["data"] == {"orders-password": "b3Jk"}

    runner2 = FakeRunner(secret_exists=False)
    KubectlExecutor(runner=runner2, backup_dir=tmp_path).apply({"op": "restore_secret", "name": "db-credentials"})
    argv, stdin = runner2.calls[-1]
    assert "apply" in argv and json.loads(stdin)["metadata"]["name"] == "db-credentials"


def test_delete_secret_refuses_without_backup_when_already_missing(tmp_path):
    ex = KubectlExecutor(runner=FakeRunner(secret_exists=False), backup_dir=tmp_path)
    msg = ex.apply({"op": "delete_secret", "name": "db-credentials"})
    assert "already" in msg


def test_executor_rejects_unknown_target():
    with pytest.raises(ValueError):
        KubectlExecutor(dry_run=True).apply({"op": "scale", "target": "kube-dns", "replicas": 0})


def test_cli_run_restore_and_list(sim_store, capsys):
    assert cli.main(["--backend", "sim", "list"]) == 0
    assert "INC-30" in capsys.readouterr().out
    assert cli.main(["--backend", "sim", "run", "INC-09"]) == 0
    assert any(p.status == "ImagePullBackOff" for p in observe.pods(sim_store.load()))
    assert cli.main(["--backend", "sim", "restore", "INC-09"]) == 0
    assert observe.is_healthy(sim_store.load())
    assert cli.main(["--backend", "sim", "run", "INC-01"]) == 0
    assert cli.main(["--backend", "sim", "reset"]) == 0
    assert spec_view(sim_store.load()) == spec_view(baseline())


def test_cli_dry_run_prints_commands(capsys):
    assert cli.main(["--backend", "k8s", "--dry-run", "run", "INC-01"]) == 0
    out = capsys.readouterr().out
    assert "kubectl -n opspilot scale statefulset/postgres --replicas=0" in out


def test_cli_unknown_incident(capsys):
    assert cli.main(["--backend", "sim", "run", "INC-99"]) == 2


def test_threshold_rewrite_also_updates_the_threshold_in_the_description():
    from chaos.executor import rewrite_threshold

    rule = {"spec": {"groups": [{"rules": [
        {"alert": "HighErrorRate", "expr": "x > 0.05",
         "annotations": {"summary": "High 5xx ratio on {{ $labels.service }}",
                         "description": '5xx ratio on {{ $labels.service }} is {{ $value | printf "%.2f" }} '
                                        "(threshold 0.05)"}},
        {"alert": "HighLatencyP95", "expr": "y > 1",
         "annotations": {"description": 'p95 latency on {{ $labels.service }} is {{ $value | printf "%.2f" }}s '
                                        "(threshold 1s)"}},
    ]}]}}
    assert rewrite_threshold(rule, "HighErrorRate", -1) and rewrite_threshold(rule, "HighLatencyP95", 0.01)
    err, lat = rule["spec"]["groups"][0]["rules"]
    assert err["expr"] == "x > -1" and err["annotations"]["description"].endswith("(threshold -1)")
    assert lat["expr"] == "y > 0.01" and lat["annotations"]["description"].endswith("(threshold 0.01s)")
    assert err["annotations"]["summary"] == "High 5xx ratio on {{ $labels.service }}"


# ------------------------------------------------------------------ secret backup: 0600, deleted after restore (S4)
def test_secret_backup_is_created_owner_only(tmp_path, monkeypatch):
    import os

    import chaos.executor as executor

    opened = []
    real_open = os.open

    def spy(path, flags, mode=0o777, *a, **k):
        opened.append((str(path), flags, mode))
        return real_open(path, flags, mode, *a, **k)

    monkeypatch.setattr(executor.os, "open", spy)
    KubectlExecutor(runner=FakeRunner(), backup_dir=tmp_path / "bk").apply({"op": "delete_secret",
                                                                            "name": "db-credentials"})
    backup = tmp_path / "bk" / "secret-db-credentials.json"
    (path, flags, mode), = [o for o in opened if o[0].endswith("secret-db-credentials.json")]
    assert mode == 0o600 and flags & os.O_CREAT and flags & os.O_TRUNC
    assert json.loads(backup.read_text())["data"] == {"orders-password": "b3Jk"}
    if os.name == "posix":  # Windows has no POSIX mode bits
        assert backup.stat().st_mode & 0o777 == 0o600
        assert (tmp_path / "bk").stat().st_mode & 0o777 == 0o700


def test_secret_backup_overwrite_stays_owner_only(tmp_path):
    import os

    backup = tmp_path / "secret-db-credentials.json"
    backup.write_text("old")
    if os.name == "posix":
        backup.chmod(0o644)
    KubectlExecutor(runner=FakeRunner(), backup_dir=tmp_path).apply({"op": "delete_secret", "name": "db-credentials"})
    assert json.loads(backup.read_text())["metadata"]["name"] == "db-credentials"
    if os.name == "posix":
        assert backup.stat().st_mode & 0o777 == 0o600


def test_secret_backup_is_deleted_after_a_successful_restore(tmp_path):
    KubectlExecutor(runner=FakeRunner(), backup_dir=tmp_path).apply({"op": "delete_secret", "name": "db-credentials"})
    backup = tmp_path / "secret-db-credentials.json"
    assert backup.exists()
    msg = KubectlExecutor(runner=FakeRunner(secret_exists=False), backup_dir=tmp_path).apply(
        {"op": "restore_secret", "name": "db-credentials"})
    assert not backup.exists() and "backup removed" in msg


def test_secret_backup_is_kept_when_the_restore_fails(tmp_path):
    KubectlExecutor(runner=FakeRunner(), backup_dir=tmp_path).apply({"op": "delete_secret", "name": "db-credentials"})

    class ApplyFails(FakeRunner):
        def __call__(self, argv, input=None, **kw):
            if "apply" in argv:
                self.calls.append((argv, input))
                return subprocess.CompletedProcess(argv, 1, "", "error: forbidden")
            return super().__call__(argv, input=input, **kw)

    with pytest.raises(ChaosError):
        KubectlExecutor(runner=ApplyFails(secret_exists=False), backup_dir=tmp_path).apply(
            {"op": "restore_secret", "name": "db-credentials"})
    assert (tmp_path / "secret-db-credentials.json").exists()
