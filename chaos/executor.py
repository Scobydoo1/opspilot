"""Executors that apply chaos ops to the simulated cluster or a real one.

`KubectlExecutor` only ever runs `kubectl -n <namespace>` commands against the
four OpsPilot workloads, the `db-credentials` secret, the k6 load Job and the
`opspilot-alerts` PrometheusRule. Restore sets known-good values, never
`rollout undo`, so run/restore are idempotent.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from simcluster.ops import apply_op
from simcluster.state import DEFAULT_THRESHOLDS, SimStore

WORKLOAD_KIND = {"gateway": "deployment", "orders": "deployment", "payments": "deployment", "postgres": "statefulset"}
SECRETS = {"db-credentials"}
RULE_NAME = "opspilot-alerts"
LOAD_JOB = "k6-load"
LOAD_CONFIGMAP = "k6-script"
K6_IMAGE = "grafana/k6:0.57.0@sha256:70af91f86cd8e142e0544a4edaf79835a80033f71974b92edd5ac36fd4442a7b"  # digest-pinned
THRESHOLD_RE = re.compile(r">\s*-?[0-9.eE+-]+\s*$")
DESCRIPTION_THRESHOLD_RE = re.compile(r"(\(threshold )-?[0-9.eE+-]+(s?\))")
_VOLATILE_META = ("uid", "resourceVersion", "creationTimestamp", "generation", "managedFields", "selfLink")


class ChaosError(ValueError):
    pass


class SimExecutor:
    def __init__(self, store: SimStore | None = None):
        self.store = store or SimStore()

    def apply(self, op: dict) -> str:
        with self.store.mutate() as state:
            return apply_op(state, op)

    def reset(self) -> str:
        self.store.reset()
        return "simulated cluster reset to baseline"


def _clean(obj: dict) -> dict:
    meta = obj.get("metadata", {})
    for key in _VOLATILE_META:
        meta.pop(key, None)
    meta.get("annotations", {}).pop("kubectl.kubernetes.io/last-applied-configuration", None)
    obj.pop("status", None)
    return obj


def _fmt(value: float) -> str:
    return format(float(value), "g")


def rewrite_threshold(rule: dict, alert: str, value: float) -> bool:
    for group in rule.get("spec", {}).get("groups", []):
        for r in group.get("rules", []):
            if r.get("alert") == alert:
                if not THRESHOLD_RE.search(r["expr"]):
                    raise ChaosError(f"{alert} expr does not end with '> <number>'")
                r["expr"] = THRESHOLD_RE.sub(f"> {_fmt(value)}", r["expr"])
                ann = r.get("annotations") or {}
                if isinstance(ann.get("description"), str):  # keep "(threshold X)" in step with the expr
                    ann["description"] = DESCRIPTION_THRESHOLD_RE.sub(rf"\g<1>{_fmt(value)}\g<2>", ann["description"])
                return True
    return False


class KubectlExecutor:
    def __init__(self, namespace: str = "opspilot", context: str | None = None, dry_run: bool = False,
                 runner=subprocess.run, backup_dir: str | os.PathLike = ".chaos",
                 loadtest_script: str | os.PathLike = "loadtest/orders.js"):
        self.namespace = namespace
        self.context = context
        self.dry_run = dry_run
        self.runner = runner
        self.backup_dir = Path(backup_dir)
        self.loadtest_script = Path(loadtest_script)
        self.commands: list[list[str]] = []

    # -- plumbing ---------------------------------------------------------
    def _argv(self, *args: str) -> list[str]:
        argv = ["kubectl", "-n", self.namespace]
        if self.context:
            argv += ["--context", self.context]
        return argv + list(args)

    def _run(self, argv: list[str], input: str | None = None):
        self.commands.append(argv)
        if self.dry_run:
            return None
        return self.runner(argv, input=input, capture_output=True, text=True, check=False)

    def _must(self, *args: str, input: str | None = None) -> str:
        res = self._run(self._argv(*args), input=input)
        if res is None:
            return "(dry-run) " + " ".join(args)
        if res.returncode != 0:
            raise ChaosError((res.stderr or res.stdout or "kubectl failed").strip())
        return (res.stdout or "").strip()

    def _query(self, *args: str):
        """Read-only call; returns CompletedProcess or None in dry-run."""
        return self._run(self._argv(*args))

    @staticmethod
    def _target(op: dict) -> tuple[str, str]:
        name = op.get("target")
        if name not in WORKLOAD_KIND:
            raise ChaosError(f"target {name!r} is not an OpsPilot workload")
        return name, WORKLOAD_KIND[name]

    # -- dispatch ---------------------------------------------------------
    def apply(self, op: dict) -> str:
        handler = getattr(self, f"_op_{op.get('op')}", None)
        if handler is None:
            raise ChaosError(f"unknown op: {op.get('op')}")
        return handler(op)

    def _op_scale(self, op):
        name, kind = self._target(op)
        return self._must("scale", f"{kind}/{name}", f"--replicas={int(op['replicas'])}")

    def _live_repo(self, name: str, kind: str) -> str:
        res = self._query("get", f"{kind}/{name}", "-o",
                          f'jsonpath={{.spec.template.spec.containers[?(@.name=="{name}")].image}}')
        image = (res.stdout or "").strip() if res is not None and res.returncode == 0 else ""
        if image:
            last = image.rsplit("/", 1)[-1]
            return image[: len(image) - len(last)] + last.split(":", 1)[0]
        registry = os.environ.get("IMAGE_REGISTRY", "").rstrip("/")
        return f"{registry}/opspilot-{name}" if registry else f"opspilot-{name}"

    def _op_set_image(self, op):
        name, kind = self._target(op)
        repo = self._live_repo(name, kind)
        return self._must("set", "image", f"{kind}/{name}", f"{name}={repo}:{op['tag']}")

    def _op_set_env(self, op):
        name, kind = self._target(op)
        pairs = [f"{k}-" if v is None else f"{k}={v}" for k, v in op["env"].items()]
        return self._must("set", "env", f"{kind}/{name}", "-c", name, *pairs)

    def _op_set_readiness_path(self, op):
        name, kind = self._target(op)
        patch = [{"op": "replace", "path": "/spec/template/spec/containers/0/readinessProbe/httpGet/path",
                  "value": op["path"]}]
        return self._must("patch", f"{kind}/{name}", "--type=json", "-p", json.dumps(patch))

    def _op_set_resources(self, op):
        name, kind = self._target(op)
        limits = [f"{k}={op[f'{k}_limit']}" for k in ("cpu", "memory") if op.get(f"{k}_limit")]
        return self._must("set", "resources", f"{kind}/{name}", "-c", name, "--limits=" + ",".join(limits))

    def _op_rollout_restart(self, op):
        name, kind = self._target(op)
        return self._must("rollout", "restart", f"{kind}/{name}")

    # -- secret (backed up before delete, so restore needs no password) ------
    def _secret_name(self, op) -> str:
        if op.get("name") not in SECRETS:
            raise ChaosError(f"secret {op.get('name')!r} is not managed by chaos")
        return op["name"]

    def _backup_path(self, name: str) -> Path:
        return self.backup_dir / f"secret-{name}.json"

    def _op_delete_secret(self, op):
        name = self._secret_name(op)
        res = self._query("get", "secret", name, "-o", "json")
        if res is not None and res.returncode != 0:
            kept = "backup kept" if self._backup_path(name).exists() else "no backup"
            return f'secret "{name}" already missing ({kept})'
        if res is not None:
            self._write_backup(self._backup_path(name), json.dumps(_clean(json.loads(res.stdout)), indent=1))
        return self._must("delete", "secret", name, "--ignore-not-found")

    def _write_backup(self, path: Path, content: str) -> None:
        """The backup holds the Secret's data (base64 credentials): owner-only
        (0600 file in a 0700 directory), never world-readable, even briefly."""
        self.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if hasattr(os, "fchmod"):  # an older backup may have been created with wider permissions
                os.fchmod(f.fileno(), 0o600)
            f.write(content)

    def _op_restore_secret(self, op):
        name = self._secret_name(op)
        res = self._query("get", "secret", name, "-o", "json")
        if res is not None and res.returncode == 0:
            return f'secret "{name}" already present'
        backup = self._backup_path(name)
        if res is None:  # dry-run
            return self._must("apply", "-f", "-", input="")
        if not backup.exists():
            raise ChaosError(f"no backup at {backup}; recreate the secret with `make secrets` or Terraform")
        out = self._must("apply", "-f", "-", input=backup.read_text(encoding="utf-8"))  # raises on failure: backup kept
        backup.unlink()  # restored: no copy of the credentials stays on disk
        return f"{out} (backup removed)"

    # -- load ---------------------------------------------------------------
    def job_manifest(self, rps: int) -> dict:
        labels = {"app": LOAD_JOB, "app.kubernetes.io/part-of": "opspilot"}
        return {
            "apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": LOAD_JOB, "namespace": self.namespace, "labels": labels},
            "spec": {
                "backoffLimit": 0, "ttlSecondsAfterFinished": 600,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "restartPolicy": "Never",
                        "automountServiceAccountToken": False,
                        "securityContext": {"runAsNonRoot": True, "runAsUser": 12345,
                                            "seccompProfile": {"type": "RuntimeDefault"}},
                        "containers": [{
                            "name": "k6", "image": K6_IMAGE, "args": ["run", "/scripts/orders.js"],
                            "env": [{"name": "RATE", "value": str(rps)}, {"name": "DURATION", "value": "30m"},
                                    {"name": "TARGET", "value": "http://gateway:8000"},
                                    {"name": "SUMMARY_FILE", "value": "/tmp/k6-summary.json"}],
                            "resources": {"requests": {"cpu": "100m", "memory": "64Mi"},
                                          "limits": {"cpu": "500m", "memory": "256Mi"}},
                            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                "capabilities": {"drop": ["ALL"]}},
                            "volumeMounts": [{"name": "script", "mountPath": "/scripts"},
                                             {"name": "tmp", "mountPath": "/tmp"}],
                        }],
                        "volumes": [{"name": "script", "configMap": {"name": LOAD_CONFIGMAP}},
                                    {"name": "tmp", "emptyDir": {"sizeLimit": "16Mi"}}],
                    },
                },
            },
        }

    def _op_start_load(self, op):
        rps = int(op["rps"])
        self._must("delete", "job", LOAD_JOB, "--ignore-not-found", "--wait=true")
        cm = self._must("create", "configmap", LOAD_CONFIGMAP, f"--from-file=orders.js={self.loadtest_script}",
                        "--dry-run=client", "-o", "yaml")
        self._must("apply", "-f", "-", input=cm)
        self._must("apply", "-f", "-", input=json.dumps(self.job_manifest(rps)))
        return f"k6 load job started at {rps} rps"

    def _op_stop_load(self, op):
        return self._must("delete", "job", LOAD_JOB, "--ignore-not-found", "--wait=false")

    # -- alert thresholds -------------------------------------------------------
    def _update_rule(self, changes: dict[str, float]) -> str:
        res = self._query("get", "prometheusrule", RULE_NAME, "-o", "json")
        if res is None:
            return self._must("replace", "-f", "-", input="")
        if res.returncode != 0:
            raise ChaosError((res.stderr or "cannot read PrometheusRule").strip())
        rule = _clean(json.loads(res.stdout))
        for alert, value in changes.items():
            if not rewrite_threshold(rule, alert, value):
                raise ChaosError(f"alert {alert} not found in {RULE_NAME}")
        return self._must("replace", "-f", "-", input=json.dumps(rule))

    def _op_set_alert_threshold(self, op):
        if op["alert"] not in DEFAULT_THRESHOLDS:
            raise ChaosError(f"alert {op['alert']} has no tunable threshold")
        return self._update_rule({op["alert"]: float(op["value"])})

    def _op_reset_alert_thresholds(self, op):
        return self._update_rule(dict(DEFAULT_THRESHOLDS))
