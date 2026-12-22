"""scripts/demo.py: whatever happens, the injected incident is restored."""

import importlib.util
import json
from pathlib import Path

import pytest

import agent.cli
import evals.run_eval

spec = importlib.util.spec_from_file_location("demo_script", Path(__file__).resolve().parents[1] / "scripts" / "demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


class FakeEnv:
    log: list[str] = []

    def __init__(self, poll_s=0):
        pass

    def wait_healthy(self, timeout_s):
        return True

    def healthy_now(self):
        return True

    def inject(self, scenario):
        self.log.append(f"inject {scenario.id}")

    def wait_alert(self, scenario, timeout_s):
        return {"alerts": []}

    def restore(self, scenario, timeout_s):
        self.log.append(f"restore {scenario.id}")
        return True


@pytest.fixture
def run_demo(monkeypatch, tmp_path):
    """Runs the demo with a fake cluster; `agent` stands for the agent's interactive session."""
    FakeEnv.log = []
    monkeypatch.setattr(evals.run_eval, "K8sEnv", FakeEnv)
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    monkeypatch.setattr(demo, "port_open", lambda port: True)
    monkeypatch.setattr(demo, "health_line", lambda: "gateway 5xx 0%")
    monkeypatch.setenv("KUBE_CONTEXT", "kind-opspilot")
    monkeypatch.chdir(tmp_path)

    def run(agent_session, *argv):
        monkeypatch.setattr(agent.cli, "main", lambda a: 0 if a[0] == "check" else agent_session(a))
        return demo.main(list(argv)), FakeEnv.log

    return run


def session(actions):
    def agent_session(argv):
        log_dir = Path(argv[argv.index("--log-dir") + 1])
        log_dir.mkdir(parents=True)
        (log_dir / "20261223T000000Z-HighErrorRate.json").write_text(json.dumps({"actions": actions}), encoding="utf-8")
        return 0
    return agent_session


def test_an_approved_fix_is_watched_then_the_incident_restored(run_demo, capsys):
    code, log = run_demo(session([{"tool": "rollback", "result": "rolled back"}]), "--incident", "INC-02")
    assert (code, log) == (0, ["inject INC-02", "restore INC-02"])
    assert "recovered by the approved action alone" in capsys.readouterr().out


def test_a_declined_fix_changes_nothing_and_is_restored(run_demo, capsys):
    code, log = run_demo(session([]))
    assert (code, log) == (0, ["inject INC-02", "restore INC-02"])
    assert "the agent changed nothing" in capsys.readouterr().out


def test_ctrl_c_at_the_prompt_still_restores(run_demo):
    def interrupted(argv):
        raise KeyboardInterrupt

    code, log = run_demo(interrupted)
    assert (code, log) == (130, ["inject INC-02", "restore INC-02"])


def test_nothing_is_injected_without_credentials(run_demo, monkeypatch):
    monkeypatch.setattr(agent.cli, "main", lambda a: 2)
    assert demo.main([]) == 2 and FakeEnv.log == []
