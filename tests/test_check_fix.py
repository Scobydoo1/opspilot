"""evals/check_fix.py: apply an answer key's own fix on the cluster and see whether the incident ends."""

import json

import pytest

from evals import check_fix
from evals.answer_key import load_answer_key


def test_the_fix_comes_from_the_answer_key():
    def commands(incident):
        return check_fix.fix_commands(load_answer_key(incident)["acceptable_actions"][0])

    assert commands("INC-10") == [["scale", "deployment/orders", "--replicas=1"]]
    assert commands("INC-01") == [["scale", "statefulset/postgres", "--replicas=1"]]
    assert commands("INC-02") == [["rollout", "undo", "deployment/orders"]]
    assert commands("INC-12") == [["rollout", "undo", "deployment/orders"], ["rollout", "undo", "deployment/payments"]]


class FakeEnv:
    """Healthy before the incident; after the fix only if `works`."""

    def __init__(self, works):
        self.works, self.log, self.executor = works, [], self

    def wait_healthy(self, timeout_s):
        return True

    def inject(self, scenario):
        self.log.append("inject")

    def wait_alert(self, scenario, timeout_s):
        return {"alerts": [{}]}

    def _must(self, *args):
        self.log.append(" ".join(args))
        return "ok"

    def healthy_now(self):
        return self.works

    def restore(self, scenario, timeout_s):
        self.log.append("restore")
        return True


@pytest.mark.parametrize("works", [True, False])
def test_reports_whether_the_incident_ended_and_always_restores(works, monkeypatch):
    monkeypatch.setattr(check_fix, "readings", lambda: {"gateway_5xx": 0.5})
    monkeypatch.setattr(check_fix, "connections", lambda env: {"orders": 2, "payments": 2})
    clock = iter(range(0, 10_000, 30))
    env = FakeEnv(works)
    out = check_fix.check(env, "INC-10", watch_s=120, poll_s=30, sleep=lambda s: None, clock=lambda: next(clock))
    assert out["fix_works"] is works and out["fix"] == ["kubectl scale deployment/orders --replicas=1"]
    assert (out["healthy_after_s"] is not None) is works
    assert env.log == ["inject", "scale deployment/orders --replicas=1", "restore"]
    json.dumps(out)


def test_restores_when_the_fix_command_fails(monkeypatch):
    env = FakeEnv(True)
    monkeypatch.setattr(check_fix, "readings", dict)
    monkeypatch.setattr(check_fix, "connections", lambda env: {})
    monkeypatch.setattr(env, "_must", lambda *a: (_ for _ in ()).throw(RuntimeError("kubectl failed")))
    with pytest.raises(RuntimeError):
        check_fix.check(env, "INC-10", watch_s=60, poll_s=30, sleep=lambda s: None)
    assert env.log[-1] == "restore"


def test_connections_are_counted_by_user():
    class Env:
        class executor:
            @staticmethod
            def _query(*args):
                return type("R", (), {"stdout": "orders 2\npayments 2\n\n"})
    assert check_fix.connections(Env) == {"orders": 2, "payments": 2}


def test_trials_are_appended(monkeypatch, tmp_path):
    outcomes = iter([True, False, True])
    monkeypatch.setattr("evals.run_eval.K8sEnv", lambda: None)
    monkeypatch.setattr(check_fix, "check", lambda env, incident, watch_s: {
        "incident": incident, "answer_key_fix": "scale orders", "fix_works": next(outcomes), "healthy_after_s": 60,
        "after_fix": [{"ratio_5xx": {}}]})
    check_fix.main(["INC-10", "--trials", "2", "--out-dir", str(tmp_path)])
    check_fix.main(["INC-10", "--out-dir", str(tmp_path)])
    saved = json.loads(next(tmp_path.glob("*/INC-10.json")).read_text(encoding="utf-8"))
    assert saved["fix_worked"] == "2 of 3 trials" and len(saved["trials"]) == 3


def test_an_incident_without_a_fix_is_refused():
    with pytest.raises(ValueError, match="INC-08"):
        check_fix.check(FakeEnv(True), "INC-08")
