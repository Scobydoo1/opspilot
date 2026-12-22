"""Chaos and action operations on the simulated cluster.

Every op mirrors a kubectl change. Pod-template changes create a rollout
revision; after each op the rollout controller is reconciled the way a
Deployment with `maxUnavailable: 0, maxSurge: 1` behaves: the new template
replaces the running pods only if its pods can start and become ready,
otherwise the rollout is stuck and the old pods keep serving.
"""

from __future__ import annotations

import time

from simcluster.state import BUGGY_IMAGE_TAG, SECRET_NAME, SimState, Workload

# Image tags that exist in the registry (anything else gives ImagePullBackOff).
EXTRA_TAGS = {BUGGY_IMAGE_TAG}
POSTGRES_TAGS = {"16"}
SECRET_USERS = {SECRET_NAME: ("orders", "payments", "postgres")}
DB_CLIENTS = ("orders", "payments")


class OpError(ValueError):
    pass


def _cpu(value: str) -> float:
    value = str(value)
    return float(value[:-1]) / 1000 if value.endswith("m") else float(value)


def _workload(state: SimState, name: str) -> Workload:
    try:
        return state.workloads[name]
    except KeyError:
        raise OpError(f'workload "{name}" not found in namespace opspilot') from None


def image_exists(state: SimState, w: Workload, tag: str) -> bool:
    if w.image_repo == "postgres":
        return tag in POSTGRES_TAGS
    return tag == state.good_tag or tag in EXTRA_TAGS


def db_up(state: SimState) -> bool:
    pg = state.workloads["postgres"]
    return pg.replicas > 0 and running_problem(state, pg) is None


def db_target_ok(env: dict) -> bool:
    return env.get("DB_HOST") == "postgres" and env.get("DB_PORT", "5432") == "5432"


def start_problem(state: SimState, w: Workload, template: dict) -> str | None:
    """Why pods from `template` cannot start and become ready, or None."""
    if not image_exists(state, w, template["image_tag"]):
        return "image"
    for secret, users in SECRET_USERS.items():
        if w.name in users and secret not in state.secrets:
            return "secret"
    if w.name in DB_CLIENTS:
        if not db_target_ok(template["env"]) or not db_up(state):
            return "db"
    if w.readiness_path is not None and template["readiness_path"] != "/ready":
        return "probe"
    return None


def running_problem(state: SimState, w: Workload) -> str | None:
    """Why the pods already created from w.active do not run, or None. A container reads its Secret
    when it is created, so a Secret deleted later does not touch it."""
    problem = start_problem(state, w, w.active)
    if problem == "secret" and all(w.rolled_at < state.secret_deleted_at.get(name, 0)
                                   for name, users in SECRET_USERS.items()
                                   if w.name in users and name not in state.secrets):
        return None
    return problem


def _record_revision(w: Workload, cause: str, clock: float) -> None:
    template = w.template()
    revisions = [r for r in w.revisions if r["template"] != template]
    next_no = max(r["revision"] for r in w.revisions) + 1 if w.revisions else 1
    revisions.append({"revision": next_no, "template": template, "change_cause": cause, "created": clock})
    w.revisions = revisions[-10:]  # revisionHistoryLimit: 10


def _change_template(state: SimState, w: Workload, cause: str, **changes) -> bool:
    before = w.template()
    for k, v in changes.items():
        setattr(w, k, v)
    if w.template() == before:
        return False
    _record_revision(w, cause, state.clock)
    w.changed_at = state.clock
    return True


def reconcile(state: SimState) -> None:
    # postgres first: whether app pods can start depends on it
    for name in ("postgres", "payments", "orders", "gateway"):
        w = state.workloads[name]
        desired = w.template()
        if desired != w.active and start_problem(state, w, desired) is None:
            w.active = desired
            w.rolled_at = state.clock


def _kind(w: Workload) -> str:
    return "deployment.apps" if w.kind == "Deployment" else "statefulset.apps"


def apply_op(state: SimState, op: dict) -> str:
    """Apply one op (spec §6 chaos ops plus the `rollback` action)."""
    state.clock = max(state.clock + 1, time.time())
    kind = op.get("op")
    handler = _HANDLERS.get(kind)
    if handler is None:
        raise OpError(f"unknown op: {kind}")
    msg = handler(state, op)
    reconcile(state)
    return msg


def _scale(state, op):
    w = _workload(state, op["target"])
    replicas = int(op["replicas"])
    if replicas < 0:
        raise OpError("replicas must be >= 0")
    created = w.replicas == 0 and replicas > 0
    w.replicas = replicas
    if created and w.kind == "StatefulSet":
        w.rolled_at = state.clock
    return f"{_kind(w)}/{w.name} scaled"


def _set_image(state, op):
    w = _workload(state, op["target"])
    tag = str(op["tag"])
    changed = _change_template(state, w, f"kubectl set image {w.name}={w.image_repo}:{tag}", image_tag=tag)
    return f"{_kind(w)}/{w.name} image updated" if changed else f"{_kind(w)}/{w.name} unchanged"


def _set_env(state, op):
    w = _workload(state, op["target"])
    env = dict(w.env)
    for key, value in op["env"].items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    pairs = " ".join(f"{k}={'' if v is None else v}" for k, v in op["env"].items())
    changed = _change_template(state, w, f"kubectl set env {w.name} {pairs}", env=env)
    return f"{_kind(w)}/{w.name} env updated" if changed else f"{_kind(w)}/{w.name} unchanged"


def _set_readiness_path(state, op):
    w = _workload(state, op["target"])
    if w.readiness_path is None:
        raise OpError(f"{w.name} has no HTTP readiness probe")
    changed = _change_template(state, w, f"readiness probe path {op['path']}", readiness_path=str(op["path"]))
    return f"{_kind(w)}/{w.name} patched" if changed else f"{_kind(w)}/{w.name} patched (no change)"


def _set_resources(state, op):
    w = _workload(state, op["target"])
    changes = {}
    if op.get("cpu_limit") is not None:
        _cpu(op["cpu_limit"])  # validate
        changes["cpu_limit"] = str(op["cpu_limit"])
    if op.get("memory_limit") is not None:
        changes["memory_limit"] = str(op["memory_limit"])
    cause = "kubectl set resources " + " ".join(f"{k}={v}" for k, v in changes.items())
    _change_template(state, w, cause, **changes)
    return f"{_kind(w)}/{w.name} resource requirements updated"


def _rollout_restart(state, op):
    w = _workload(state, op["target"])
    _change_template(state, w, "kubectl rollout restart", restart_gen=w.restart_gen + 1)
    return f"{_kind(w)}/{w.name} restarted"


def _rollback(state, op):
    w = _workload(state, op["target"])
    if w.kind != "Deployment":
        raise OpError(f"rollback is only supported for deployments, not {w.name}")
    wanted = op.get("revision")
    revisions = sorted(w.revisions, key=lambda r: r["revision"])
    if wanted in (None, 0):
        if len(revisions) < 2:
            raise OpError(f"no rollout history found for deployment {w.name}")
        target = revisions[-2]
    else:
        matches = [r for r in revisions if r["revision"] == int(wanted)]
        if not matches:
            raise OpError(f'unable to find specified revision {wanted} in history')
        target = matches[0]
    w.apply_template(target["template"])
    _record_revision(w, target["change_cause"], state.clock)
    w.changed_at = state.clock
    return f"deployment.apps/{w.name} rolled back"


def _delete_secret(state, op):
    name = op["name"]
    if name not in state.secrets:
        return f'secret "{name}" not found (already deleted)'
    state.secrets.remove(name)
    state.secret_deleted_at[name] = state.clock
    return f'secret "{name}" deleted'


def _restore_secret(state, op):
    name = op["name"]
    if name not in state.secrets:
        state.secrets.append(name)
    state.secret_deleted_at.pop(name, None)
    return f"secret/{name} restored"


def _start_load(state, op):
    state.load_rps = int(op["rps"])
    return f"load started at {state.load_rps} rps"


def _stop_load(state, op):
    state.load_rps = 0
    return "load stopped"


def _set_alert_threshold(state, op):
    alert = op["alert"]
    if alert not in ("HighErrorRate", "HighLatencyP95"):
        raise OpError(f"alert {alert} has no tunable threshold")
    state.alert_thresholds[alert] = float(op["value"])
    return f"prometheusrule.monitoring.coreos.com/opspilot-alerts configured ({alert} > {op['value']})"


def _reset_alert_thresholds(state, op):
    state.alert_thresholds = {}
    return "prometheusrule.monitoring.coreos.com/opspilot-alerts configured (default thresholds)"


_HANDLERS = {
    "scale": _scale,
    "set_image": _set_image,
    "set_env": _set_env,
    "set_readiness_path": _set_readiness_path,
    "set_resources": _set_resources,
    "rollout_restart": _rollout_restart,
    "rollback": _rollback,
    "delete_secret": _delete_secret,
    "restore_secret": _restore_secret,
    "start_load": _start_load,
    "stop_load": _stop_load,
    "set_alert_threshold": _set_alert_threshold,
    "reset_alert_thresholds": _reset_alert_thresholds,
}

CHAOS_OPS = frozenset(_HANDLERS) - {"rollback"}
