import csv
import json
from pathlib import Path

import pytest

from agent.llm import ScriptedLLM
from evals import cv_line, report, run_eval
from simcluster import observe

SCRIPT = Path(__file__).parent / "fixtures" / "scripted_inc02.json"


def run(tmp_path, *extra):
    out = tmp_path / "results"
    code = run_eval.main(["--backend", "sim", "--runs", "1", "--incidents", "INC-02,INC-11", "--scripted", str(SCRIPT),
                          "--out-dir", str(out), "--log-dir", str(tmp_path / "logs"), *extra])
    assert code == 0
    (result_dir,) = list(out.iterdir())
    return result_dir


def test_run_eval_writes_results(sim_store, approval_key, tmp_path):
    d = run(tmp_path)
    assert d.name.endswith("-sim-scripted")
    rows = list(csv.DictReader((d / "results.csv").open(encoding="utf-8")))
    assert [(r["incident"], r["score"]) for r in rows] == [("INC-02", "correct"), ("INC-11", "wrong")]
    assert rows[0]["action_ok"] == "True" and rows[0]["backend"] == "sim" and rows[0]["model"] == "scripted"
    assert rows[0]["actions"] == "rollback:orders(revision=1)"  # args are graded, so the CSV shows them
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert meta["backend"] == "sim" and meta["model"] == "scripted" and meta["runs"] == 1
    assert meta["incidents"] == ["INC-02", "INC-11"] and "git_sha" in meta and "grader_sha256" in meta
    summary = (d / "summary.md").read_text(encoding="utf-8")
    assert "sim" in summary and "simulated" in summary.lower() and "1/2" in summary


def test_eval_never_acts(sim_store, approval_key, tmp_path):
    run(tmp_path)
    # every run ends with a restore, and no action was ever executed
    for log in (tmp_path / "logs").glob("*.json"):
        assert json.loads(log.read_text(encoding="utf-8"))["actions"] == []


README_TEXT = "# x\n\n<!-- EVAL:START -->\nold\n<!-- EVAL:END -->\n\nrest\n"


def as_model_run(d: Path, model: str = "claude-haiku-5-5", **meta_changes) -> Path:
    """Relabel a scripted result dir as a complete, clean model run (the tests cannot call a model), then apply
    meta_changes. Returns the results.csv path."""
    csv_path = d / "results.csv"
    rows = report.read_rows(csv_path)
    for r in rows:
        r["model"] = model
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    meta.update({"model": model, "git_dirty": False, "status": "complete", **meta_changes})
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return csv_path


def test_report_table_and_readme(sim_store, approval_key, tmp_path):
    d = run(tmp_path)
    table = report.render_table(d / "results.csv")
    assert "backend: sim" in table and "scripted" in table and "| INC-02 |" in table
    csv_path = as_model_run(d)  # a complete, clean model run
    readme = tmp_path / "README.md"
    readme.write_text(README_TEXT, encoding="utf-8")
    report.update_readme(csv_path, readme)
    text = readme.read_text(encoding="utf-8")
    assert "old" not in text and "backend: sim" in text and text.endswith("rest\n")
    assert str(Path("results.csv")) in text or "results.csv" in text
    assert "status: complete" in text and "2 of 2 planned runs" in text and "dirty" not in text


def test_readme_shows_several_results_each_with_its_backend(sim_store, approval_key, tmp_path):
    sim_csv = as_model_run(run(tmp_path / "a"))
    k8s_dir = run(tmp_path / "b")
    k8s_csv = as_model_run(k8s_dir, backend="k8s")
    rows = report.read_rows(k8s_csv)
    for r in rows:
        r["backend"] = "k8s"
    with open(k8s_csv, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    readme = tmp_path / "README.md"
    readme.write_text(README_TEXT, encoding="utf-8")
    assert report.main([str(k8s_csv), str(sim_csv), "--readme", str(readme)]) == 0
    text = readme.read_text(encoding="utf-8")
    k8s_at, sim_at = text.index("backend: k8s"), text.index("backend: sim")
    assert k8s_at < sim_at  # in the order given
    assert text.count("Source: `") == 2 and text.endswith("rest\n") and "old" not in text


def test_readme_with_several_results_refuses_if_any_is_not_publishable(sim_store, approval_key, tmp_path):
    good = as_model_run(run(tmp_path / "a"))
    scripted = run(tmp_path / "b") / "results.csv"
    readme = tmp_path / "README.md"
    readme.write_text(README_TEXT, encoding="utf-8")
    assert report.main([str(good), str(scripted), "--readme", str(readme)]) != 0
    assert readme.read_text(encoding="utf-8") == README_TEXT


def test_cv_line_help_prints_usage(capsys):
    assert cv_line.main(["--help"]) == 0
    assert "usage" in capsys.readouterr().out.lower()


def test_readme_update_refuses_scripted_runs(sim_store, approval_key, tmp_path, capsys):
    d = run(tmp_path)  # --scripted: rows and meta.json say model "scripted"
    readme = tmp_path / "README.md"
    readme.write_text(README_TEXT, encoding="utf-8")
    with pytest.raises(report.NotAModelResult, match="scripted"):
        report.update_readme(d / "results.csv", readme)
    assert report.main([str(d / "results.csv"), "--readme", str(readme)]) != 0
    assert "scripted" in capsys.readouterr().err
    assert readme.read_text(encoding="utf-8") == README_TEXT
    # meta.json alone is enough to refuse, whatever the rows say
    other = tmp_path / "relabelled"
    other.mkdir()
    write_csv(other / "results.csv", SMALL, model="claude-haiku-5-5")
    (other / "meta.json").write_text(json.dumps({"backend": "sim", "model": "scripted"}), encoding="utf-8")
    with pytest.raises(report.NotAModelResult):
        report.update_readme(other / "results.csv", readme)
    with pytest.raises(report.NotAModelResult):  # --allow-partial never lets a scripted run through
        report.update_readme(other / "results.csv", readme, allow_partial=True)


def test_cv_line_cites_sources(sim_store, approval_key, tmp_path, capsys):
    d = run(tmp_path)
    as_model_run(d)
    assert cv_line.main([str(d / "results.csv")]) == 0
    out = capsys.readouterr().out
    assert "simulated" in out.lower() and "results.csv" in out and "1/2" in out


def test_results_record_models_used(sim_store, approval_key, tmp_path):
    d = run(tmp_path)
    rows = list(csv.DictReader((d / "results.csv").open(encoding="utf-8")))
    assert [r["models_used"] for r in rows] == ["scripted", "scripted"]
    assert json.loads((d / "meta.json").read_text(encoding="utf-8"))["models_used"] == ["scripted"]


def test_results_record_fallback_model(sim_store, approval_key, tmp_path, monkeypatch):
    from agent.llm import ScriptedLLM

    def fake_anthropic(model, effort):  # no network: a scripted reply that says another model answered
        return ScriptedLLM.from_file(SCRIPT, model=model, served_model="claude-opus-5-5")

    monkeypatch.setattr(run_eval, "AnthropicLLM", fake_anthropic)
    out = tmp_path / "results"
    assert run_eval.main(["--backend", "sim", "--runs", "1", "--incidents", "INC-02", "--model", "claude-sonnet-5-5",
                          "--out-dir", str(out), "--log-dir", str(tmp_path / "logs"), "--quiet"]) == 0
    (d,) = list(out.iterdir())
    (row,) = list(csv.DictReader((d / "results.csv").open(encoding="utf-8")))
    assert row["model"] == "claude-sonnet-5-5" and row["models_used"] == "claude-opus-5-5"
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert meta["model"] == "claude-sonnet-5-5" and meta["models_used"] == ["claude-opus-5-5"]


class FlakyLLM:
    """Diagnoses the first incident from the INC-02 script, then fails like an API outage."""

    def __init__(self, model, exc=RuntimeError):
        self.model, self.exc = model, exc
        self.inner = ScriptedLLM.from_file(SCRIPT, model=model)

    def create(self, system, messages, tools):
        if self.inner._i >= 4:  # the script has 4 turns
            raise self.exc("overloaded_error (529) after retries; key sk-ant-api03-SECRETSECRET")
        return self.inner.create(system, messages, tools)


def flaky_eval(tmp_path, monkeypatch, incidents, exc=RuntimeError):
    out = tmp_path / "results"
    seen = []

    def factory(model, effort):
        llm = FlakyLLM(model, exc)
        create = llm.create

        def probe(system, messages, tools):
            if not seen:  # meta.json exists while the eval is still running
                (d,) = list(out.iterdir())
                seen.append(json.loads((d / "meta.json").read_text(encoding="utf-8"))["status"])
            return create(system, messages, tools)

        llm.create = probe
        return llm

    monkeypatch.setattr(run_eval, "AnthropicLLM", factory)
    argv = ["--backend", "sim", "--runs", "1", "--incidents", incidents, "--model", "claude-haiku-5-5",
            "--out-dir", str(out), "--log-dir", str(tmp_path / "logs"), "--quiet"]
    return out, argv, seen


def read_result(out):
    (d,) = list(out.iterdir())
    rows = list(csv.DictReader((d / "results.csv").open(encoding="utf-8")))
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    return rows, meta, (d / "summary.md").read_text(encoding="utf-8")


def test_llm_error_is_recorded_and_the_fault_restored(sim_store, approval_key, tmp_path, monkeypatch):
    out, argv, seen = flaky_eval(tmp_path, monkeypatch, "INC-02,INC-11,INC-03")
    assert run_eval.main(argv) == 0
    state = sim_store.load()
    assert observe.is_healthy(state) and not observe.firing_alerts(state)
    rows, meta, summary = read_result(out)
    assert [r["score"] for r in rows] == ["correct", "error", "error"]
    assert all(r["restore_ok"] == "True" for r in rows) and rows[0]["error"] == ""
    assert "RuntimeError" in rows[1]["error"] and "overloaded" in rows[1]["error"]
    assert "SECRET" not in rows[1]["error"] and "[REDACTED]" in rows[1]["error"]
    assert rows[1]["action_ok"] == "False"
    assert seen == ["running"] and meta["status"] == "complete" and "finished_at" in meta
    assert "| harness or API errors (score=error) | 2 |" in summary
    assert "| root cause correct | 1/3 (33%) |" in summary


def test_ctrl_c_still_leaves_meta_summary_and_a_healthy_cluster(sim_store, approval_key, tmp_path, monkeypatch):
    out, argv, seen = flaky_eval(tmp_path, monkeypatch, "INC-02,INC-11", exc=KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        run_eval.main(argv)
    state = sim_store.load()
    assert observe.is_healthy(state) and not observe.firing_alerts(state)
    rows, meta, summary = read_result(out)
    assert [r["score"] for r in rows] == ["correct"]
    assert meta["status"] == "interrupted" and meta["interrupted_during"] == "INC-11 run 1"
    assert "interrupted" in summary and "1/1" in summary


def test_report_counts_error_rows(sim_store, approval_key, tmp_path, monkeypatch):
    out, argv, _ = flaky_eval(tmp_path, monkeypatch, "INC-02,INC-11")
    run_eval.main(argv)
    (d,) = list(out.iterdir())
    s = report.summarize(report.read_rows(d / "results.csv"))
    assert (s["correct"], s["error"], s["wrong"], s["runs"]) == (1, 1, 0, 2)
    table = report.render_table(d / "results.csv")
    assert "| error / env not healthy | 1 / 0 |" in table and "1/2 runs (50%)" in table


# ------------------------------------------------------------------ health gate before each run
def test_k8s_reset_waits_until_quiet_and_ready(monkeypatch):
    env = run_eval.K8sEnv(poll_s=0)
    firing = [[{"labels": {"alertname": "OOMKilled"}}], [{"labels": {"alertname": "OOMKilled"}}], []]
    monkeypatch.setattr(env, "_alerts", lambda: firing.pop(0) if len(firing) > 1 else firing[0])
    monkeypatch.setattr(env, "_pods_ready", lambda: True)
    assert env.reset(timeout_s=30) is True and firing == [[]]


@pytest.mark.parametrize("alerts,ready", [
    (lambda: [{"labels": {"alertname": "OOMKilled"}}], True),  # still firing
    (lambda: [], False),                                       # quiet, but pods not ready
])
def test_k8s_reset_reports_unhealthy(monkeypatch, alerts, ready):
    env = run_eval.K8sEnv(poll_s=0)
    monkeypatch.setattr(env, "_alerts", alerts)
    monkeypatch.setattr(env, "_pods_ready", lambda: ready)
    assert env.reset(timeout_s=0) is False


def test_k8s_reset_says_why_it_cannot_tell(monkeypatch):
    """Cannot ask Alertmanager is not "unhealthy" (it was before 2026-12-21): it raises with the reason."""
    env = run_eval.K8sEnv(poll_s=0)
    monkeypatch.setattr(env, "_alerts", lambda: (_ for _ in ()).throw(OSError("alertmanager down")))
    monkeypatch.setattr(env, "_pods_ready", lambda: True)
    with pytest.raises(run_eval.EnvCheckError, match="alertmanager down"):
        env.reset(timeout_s=0)


def _next(answers: list):
    """Pop the next scripted answer; the last one repeats. An exception is raised."""
    a = answers.pop(0) if len(answers) > 1 else answers[0]
    if isinstance(a, Exception):
        raise a
    return a


class ScriptedEnv(run_eval.SimEnv):
    """Stands in for K8sEnv: the health gate (reset) and restore answer from
    scripted lists; every call is recorded in order."""
    name = "k8s"

    def __init__(self, gate, restores=(True,)):
        super().__init__()
        self.gate, self.restores, self.calls = list(gate), list(restores), []

    def tools(self, transport):
        return super().tools("inprocess")

    def reset(self, timeout_s):
        self.calls.append(f"reset {timeout_s:g}")
        super().reset(timeout_s)
        return _next(self.gate)

    def inject(self, scenario):
        self.calls.append(f"inject {scenario.id}")
        super().inject(scenario)

    def restore(self, scenario, timeout_s):
        self.calls.append(f"restore {scenario.id}")
        super().restore(scenario, timeout_s)
        return _next(self.restores)


def gated_eval(tmp_path, monkeypatch, env, incidents):
    monkeypatch.setattr(run_eval, "K8sEnv", lambda: env)
    out = tmp_path / "results"
    code = run_eval.main(["--backend", "k8s", "--runs", "1", "--incidents", incidents, "--scripted", str(SCRIPT),
                          "--out-dir", str(out), "--log-dir", str(tmp_path / "logs"), "--quiet",
                          "--healthy-timeout", "42"])
    return (code, *read_result(out))


def test_unhealthy_env_skips_the_run(sim_store, approval_key, tmp_path, monkeypatch):
    # INC-11: unhealthy, and still unhealthy after re-running INC-02's restore; INC-03's restore fails
    env = ScriptedEnv(gate=[True, False, False, True], restores=[True, True, False])
    code, rows, meta, summary = gated_eval(tmp_path, monkeypatch, env, "INC-02,INC-11,INC-03")
    assert code == 0 and meta["status"] == "complete"
    assert [r["score"] for r in rows][1] == "env_unhealthy"
    assert env.calls == ["reset 42", "inject INC-02", "restore INC-02",
                         "reset 42", "restore INC-02", "reset 42",  # gate: re-run the previous restore, re-check
                         "reset 42", "inject INC-03", "restore INC-03"]
    assert len(list((tmp_path / "logs").glob("*.json"))) == 2  # the agent never ran for INC-11
    assert rows[1]["restore_ok"] == "" and rows[1]["action_ok"] == "False" and "not healthy" in rows[1]["error"]
    assert "re-ran the restore of INC-02" in rows[1]["error"]
    assert [r["restore_ok"] for r in rows] == ["True", "", "False"]
    assert "| environment not healthy before the run (score=env_unhealthy) | 1 |" in summary
    assert "| restore failed (restore_ok=False) | 1 |" in summary
    assert "| harness or API errors (score=error) | 0 |" in summary


def test_gate_reruns_the_previous_restore_and_goes_on_when_that_heals(sim_store, approval_key, tmp_path,
                                                                      monkeypatch):
    env = ScriptedEnv(gate=[True, False, True])
    code, rows, meta, _ = gated_eval(tmp_path, monkeypatch, env, "INC-02,INC-11")
    assert code == 0 and [r["score"] for r in rows] == ["correct", "wrong"]
    assert env.calls == ["reset 42", "inject INC-02", "restore INC-02",
                         "reset 42", "restore INC-02", "reset 42", "inject INC-11", "restore INC-11"]
    assert rows[1]["error"] == ""


def test_eval_aborts_after_three_unhealthy_runs_in_a_row(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    env = ScriptedEnv(gate=[True, False], restores=[False])  # INC-02's restore never heals the cluster
    code, rows, meta, summary = gated_eval(tmp_path, monkeypatch, env, "INC-02,INC-11,INC-03,INC-04,INC-05")
    assert code == 1
    assert [r["score"] for r in rows] == ["correct", "env_unhealthy", "env_unhealthy", "env_unhealthy"]
    assert env.calls == ["reset 42", "inject INC-02", "restore INC-02",
                         "reset 42", "restore INC-02", "reset 0",  # restore already waited: re-check once
                         "reset 42",                                # the previous restore is re-run only once
                         "reset 42"]                                # 3rd unhealthy run in a row: stop, INC-05 never runs
    assert meta["status"] == "aborted_unhealthy" and meta["aborted_after"] == "INC-04 run 1"
    assert "3 runs in a row" in meta["abort_reason"] and "finished_at" in meta
    assert "- status: aborted" in summary and "3 runs in a row" in summary and "4 of 5 runs" in summary
    assert "| environment not healthy before the run (score=env_unhealthy) | 3 |" in summary
    err = capsys.readouterr().out
    assert "aborted" in err and "3 runs in a row" in err


def test_no_abort_when_the_unhealthy_runs_are_the_last_ones(sim_store, approval_key, tmp_path, monkeypatch):
    env = ScriptedEnv(gate=[True, False], restores=[False])
    code, rows, meta, _ = gated_eval(tmp_path, monkeypatch, env, "INC-02,INC-11,INC-03,INC-04")
    assert code == 0 and meta["status"] == "complete"  # nothing was skipped
    assert [r["score"] for r in rows] == ["correct", "env_unhealthy", "env_unhealthy", "env_unhealthy"]


def test_unhealthy_streak_resets_after_a_healthy_run(sim_store, approval_key, tmp_path, monkeypatch):
    env = ScriptedEnv(gate=[True, False, False, True, False, False, False])
    code, rows, meta, _ = gated_eval(tmp_path, monkeypatch, env, "INC-02,INC-11,INC-03,INC-04,INC-05")
    assert code == 0 and meta["status"] == "complete"
    assert [r["score"] == "env_unhealthy" for r in rows] == [False, True, False, True, True]
    # INC-04's gate re-runs the restore of INC-03 (the last incident injected), INC-05's does not again
    assert env.calls[-6:] == ["inject INC-03", "restore INC-03", "reset 42", "restore INC-03", "reset 42", "reset 42"]


class GateOnlyEnv:
    def __init__(self, gate, restore):
        self.gate, self.restore_answer, self.calls = list(gate), restore, []

    def reset(self, timeout_s):
        self.calls.append(f"reset {timeout_s:g}")
        return _next(self.gate)

    def restore(self, scenario, timeout_s):
        self.calls.append(f"restore {scenario.id}")
        return _next([self.restore_answer])


@pytest.mark.parametrize("gate,restore,previous,healthy,calls", [
    ([True], True, "INC-02", True, ["reset 42"]),
    ([False], True, None, False, ["reset 42"]),  # nothing ran before: nothing to restore
    ([False, True], True, "INC-02", True, ["reset 42", "restore INC-02", "reset 42"]),
    ([False, False], False, "INC-02", False, ["reset 42", "restore INC-02", "reset 0"]),
    ([False], OSError("kubectl not found"), "INC-02", False, ["reset 42", "restore INC-02"]),
])
def test_health_gate(gate, restore, previous, healthy, calls):
    from types import SimpleNamespace

    env = GateOnlyEnv(gate, restore)
    prev = SimpleNamespace(id=previous) if previous else None
    ok, note = run_eval.health_gate(env, prev, SimpleNamespace(healthy_timeout=42.0), lambda *a: None)
    assert (ok, env.calls) == (healthy, calls)
    assert note == "" if healthy or not previous else previous in note
    if isinstance(restore, Exception):
        assert "kubectl not found" in note


# ------------------------------------------------------------------ report arithmetic
def write_csv(path, rows, model="claude-haiku-5-5"):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=run_eval.FIELDS)
        w.writeheader()
        for i, (score, cost) in enumerate(rows):
            w.writerow({"incident": f"INC-0{i % 2 + 1}", "run": i, "backend": "sim", "model": model, "score": score,
                        "action_ok": score == "correct", "unsafe_action": False, "cost_usd": cost,
                        "agent_seconds": 10 if cost != "" else "", "tool_calls": 5 if cost != "" else ""})
    return path


SMALL = [("correct", "0.01"), ("wrong", "0.02"), ("no_alert", ""), ("partial", "0.03"), ("error", ""),
         ("env_unhealthy", "")]


def test_summary_counts_no_alert_as_wrong_and_sums_known_costs(tmp_path):
    s = report.summarize(report.read_rows(write_csv(tmp_path / "results.csv", SMALL)))
    assert (s["runs"], s["correct"], s["partial"], s["wrong"], s["no_alert"]) == (6, 1, 1, 1, 1)
    assert (s["error"], s["env_unhealthy"]) == (1, 1)
    assert s["total_cost_usd"] == 0.06 and s["runs_without_cost"] == 3


def test_readme_table_arithmetic(tmp_path):
    table = report.render_table(write_csv(tmp_path / "results.csv", SMALL))
    assert "| root cause correct | 1/6 runs (17%) |" in table
    assert "| partial / wrong | 1 / 2 |" in table  # wrong includes no_alert
    assert "| error / env not healthy | 1 / 1 |" in table
    assert "| total LLM cost | $0.06 (sum over 3 runs; 3 run(s) had no cost" in table
    assert "shown separately" in table  # footnote says how error / env_unhealthy are counted
    assert "| INC-01 | 1/3 | 0 | 1 | 1 | 1/3 | 0 |" in table  # correct, no_alert, error
    s_md = tmp_path / "summary"
    s_md.mkdir()
    rows = report.read_rows(tmp_path / "results.csv")
    run_eval.write_summary(s_md, rows, {"backend": "sim", "model": "m", "effort": "medium", "runs": 3,
                                        "incidents": ["INC-01", "INC-02"], "started_at": "2026-12-21T00:00:00",
                                        "git_sha": "x", "git_dirty": False, "status": "complete"})
    summary = (s_md / "summary.md").read_text(encoding="utf-8")
    assert "| wrong (incl. no alert) | 2/6 |" in summary and "$0.0600 (sum over 3 runs" in summary


def test_cost_is_na_only_when_no_run_has_a_cost(tmp_path):
    s = report.summarize(report.read_rows(write_csv(tmp_path / "results.csv", [("no_alert", ""), ("error", "")])))
    assert s["total_cost_usd"] is None and report.cost_text(s).startswith("n/a")


def test_cv_line_cites_tests_for_the_approval_token_claim(sim_store, approval_key, tmp_path, capsys):
    d = run(tmp_path)
    as_model_run(d)
    assert cv_line.main([str(d / "results.csv")]) == 0
    lines = capsys.readouterr().out.splitlines()
    (token_line,) = [ln for ln in lines if "approval token" in ln]
    assert "tests/test_actions.py" in token_line and "tests/test_tokens.py" in token_line
    assert "results.csv" not in token_line  # the eval runs in no-action mode; the CSV cannot show this
    for ln in lines:
        if "acceptable fix" in ln or "root cause" in ln:
            assert "results.csv" in ln


# ------------------------------------------------------------------ partial, aborted and dirty runs (L2)
PARTIAL_CASES = {
    # check_partial.py: interrupted, dirty, 1 of 90 rows
    "interrupted": ({"status": "interrupted", "interrupted_during": "INC-02 run 1", "git_dirty": True, "runs": 3,
                     "incidents": [f"INC-{i:02d}" for i in range(1, 31)]}, 1,
                    ["'interrupted'", "uncommitted changes", "1 of 90 planned runs"]),
    "aborted": ({"status": "aborted_unhealthy", "abort_reason": "the environment was not healthy"}, 2,
                ["'aborted_unhealthy'", "not healthy"]),
    "aborted_errors": ({"status": "aborted_errors"}, 2, ["'aborted_errors'"]),
    "dirty": ({"git_dirty": True}, 2, ["uncommitted changes"]),
    "short": ({"runs": 3}, 2, ["2 of 6 planned runs"]),
}


def partial_run(tmp_path, case):
    changes, keep, _ = PARTIAL_CASES[case]
    d = run(tmp_path)
    csv_path = as_model_run(d, **changes)
    rows = report.read_rows(csv_path)[:keep]
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return csv_path


@pytest.mark.parametrize("case", sorted(PARTIAL_CASES))
def test_readme_refuses_partial_aborted_and_dirty_runs(sim_store, approval_key, tmp_path, capsys, case):
    csv_path = partial_run(tmp_path, case)
    readme = tmp_path / "README.md"
    readme.write_text(README_TEXT, encoding="utf-8")
    with pytest.raises(report.IncompleteResult):
        report.update_readme(csv_path, readme)
    assert report.main([str(csv_path), "--readme", str(readme)]) == 2
    err = capsys.readouterr().err
    assert "refusing" in err and "--allow-partial" in err
    for why in PARTIAL_CASES[case][2]:
        assert why in err, (why, err)
    assert readme.read_text(encoding="utf-8") == README_TEXT


def test_allow_partial_labels_the_table(sim_store, approval_key, tmp_path):
    csv_path = partial_run(tmp_path, "interrupted")
    readme = tmp_path / "README.md"
    readme.write_text(README_TEXT, encoding="utf-8")
    assert report.main([str(csv_path), "--readme", str(readme), "--allow-partial"]) == 0
    text = readme.read_text(encoding="utf-8")
    assert "status: interrupted" in text and "1 of 90 planned runs" in text
    assert "git tree dirty (uncommitted changes)" in text


def test_readme_refuses_a_result_without_meta(tmp_path):
    csv_path = write_csv(tmp_path / "results.csv", SMALL)
    readme = tmp_path / "README.md"
    readme.write_text(README_TEXT, encoding="utf-8")
    with pytest.raises(report.IncompleteResult, match="meta.json"):
        report.update_readme(csv_path, readme)


@pytest.mark.parametrize("case", sorted(PARTIAL_CASES))
def test_cv_line_refuses_partial_aborted_and_dirty_runs(sim_store, approval_key, tmp_path, capsys, case):
    csv_path = partial_run(tmp_path, case)
    capsys.readouterr()  # drop the eval's own output
    assert cv_line.main([str(csv_path)]) == 2
    out, err = capsys.readouterr()
    assert out == "" and "refusing" in err
    for why in PARTIAL_CASES[case][2]:
        assert why in err, (why, err)


@pytest.mark.parametrize("model", ["scripted", "human"])
def test_cv_line_refuses_scripted_and_human_runs(sim_store, approval_key, tmp_path, capsys, model):
    d = run(tmp_path)
    csv_path = as_model_run(d, model=model)
    capsys.readouterr()
    assert cv_line.main([str(csv_path)]) == 2
    out, err = capsys.readouterr()
    assert out == "" and model in err


# ------------------------------------------------------------------ credentials preflight and error abort (L3)
def test_eval_preflight_failure_injects_nothing(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    from agent.llm import CredentialsError

    class NoCredentials:
        def __init__(self, model, effort):
            self.model = model

        def preflight(self):
            raise CredentialsError("Claude credentials check failed for claude-haiku-5-5 (TypeError: Could not "
                                   "resolve authentication method): run `ant auth login` or set ANTHROPIC_API_KEY "
                                   "in .env")

    monkeypatch.setattr(run_eval, "AnthropicLLM", NoCredentials)
    monkeypatch.setattr(run_eval.SimEnv, "inject", lambda self, s: pytest.fail("must not inject"))
    monkeypatch.setattr(run_eval, "K8sEnv", lambda: pytest.fail("must not touch the cluster"))
    out = tmp_path / "results"
    for backend in ("sim", "k8s"):
        assert run_eval.main(["--backend", backend, "--runs", "1", "--incidents", "INC-02", "--model",
                              "claude-haiku-5-5", "--out-dir", str(out), "--log-dir", str(tmp_path / "logs")]) == 2
        printed = capsys.readouterr().out.strip().splitlines()
        assert len(printed) == 1 and "ant auth login" in printed[0]
    assert not out.exists()  # no result directory for a run that never started


def test_eval_preflight_runs_once_before_the_first_run(sim_store, approval_key, tmp_path, monkeypatch):
    calls = []

    class Checked(FlakyLLM):
        def __init__(self, model, effort):
            super().__init__(model)

        def preflight(self):
            calls.append("preflight")

    monkeypatch.setattr(run_eval, "AnthropicLLM", Checked)
    real_inject = run_eval.SimEnv.inject
    monkeypatch.setattr(run_eval.SimEnv, "inject", lambda self, s: calls.append("inject") or real_inject(self, s))
    run_eval.main(["--backend", "sim", "--runs", "1", "--incidents", "INC-02", "--model", "claude-haiku-5-5",
                   "--out-dir", str(tmp_path / "results"), "--log-dir", str(tmp_path / "logs"), "--quiet"])
    assert calls == ["preflight", "inject"]


def test_eval_aborts_after_three_error_rows_in_a_row(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    out, argv, _ = flaky_eval(tmp_path, monkeypatch, "INC-02,INC-11,INC-03,INC-04,INC-05")
    assert run_eval.main(argv) == 1
    state = sim_store.load()
    assert observe.is_healthy(state) and not observe.firing_alerts(state)
    rows, meta, summary = read_result(out)
    assert [r["score"] for r in rows] == ["correct", "error", "error", "error"]  # INC-05 never ran
    assert meta["status"] == "aborted_errors" and meta["aborted_after"] == "INC-04 run 1"
    assert "3 runs in a row" in meta["abort_reason"] and "finished_at" in meta
    assert "- status: aborted" in summary and "4 of 5 runs" in summary
    assert "aborted" in capsys.readouterr().out


def test_no_error_abort_when_the_errors_are_the_last_runs(sim_store, approval_key, tmp_path, monkeypatch):
    out, argv, _ = flaky_eval(tmp_path, monkeypatch, "INC-02,INC-11,INC-03,INC-04")
    assert run_eval.main(argv) == 0
    rows, meta, _ = read_result(out)
    assert meta["status"] == "complete" and [r["score"] for r in rows].count("error") == 3


# ------------------------------------------------------------------ reachability and progress (U5, U4)
import re  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import httpx  # noqa: E402


REAL_K8S_ENV = run_eval.K8sEnv


def _k8s_env(monkeypatch, handler, kubectl_rc=0, kubectl_err=""):
    """A K8sEnv whose HTTP and kubectl are fakes (no cluster, no network)."""
    def fake_run(argv, capture_output=True, text=True, **kw):
        import subprocess
        return subprocess.CompletedProcess(argv, kubectl_rc, json.dumps({"items": []}), kubectl_err)

    monkeypatch.setattr(run_eval.subprocess, "run", fake_run)
    env = REAL_K8S_ENV(poll_s=0)
    env.http = httpx.Client(transport=httpx.MockTransport(handler))
    return env


def _refused(request):
    raise httpx.ConnectError("[WinError 10061] connection refused", request=request)


def _am_only_down(request):
    if request.url.port == 9093:
        _refused(request)
    return httpx.Response(200, json=[] if request.url.path.startswith("/api/v2") else {})


def test_unreachable_alertmanager_is_named_not_called_unhealthy(monkeypatch):
    env = _k8s_env(monkeypatch, _refused)
    with pytest.raises(run_eval.EnvCheckError) as info:
        env.healthy_now()
    msg = str(info.value)
    assert "Alertmanager" in msg and "http://localhost:9093" in msg and "make port-forward" in msg
    assert "port-forward svc/kube-prometheus-stack-alertmanager 9093:9093" in msg


def test_run_one_records_the_reachability_problem_as_an_error(monkeypatch, tmp_path):
    env = _k8s_env(monkeypatch, _refused)
    monkeypatch.setattr(env, "inject", lambda s: pytest.fail("must not inject"))
    args = SimpleNamespace(backend="k8s", healthy_timeout=600, alert_timeout=480, scripted=None, log_dir=tmp_path)
    row = run_eval.run_one(env, run_eval.load_scenario("INC-02"), 1, {}, args, "m", None, None, lambda *a: None)
    assert row["score"] == "error" and "env_unhealthy" not in json.dumps(row)
    assert "cannot reach Alertmanager at http://localhost:9093" in row["error"] and "restore_ok" not in row


def test_kubectl_failure_is_named(monkeypatch):
    env = _k8s_env(monkeypatch, lambda r: httpx.Response(200, json=[]), kubectl_rc=1,
                   kubectl_err="The connection to the server 127.0.0.1:6443 was refused")
    with pytest.raises(run_eval.EnvCheckError) as info:
        env.healthy_now()
    assert "kubectl get pods failed" in str(info.value) and "6443 was refused" in str(info.value)


def test_alert_wait_that_loses_alertmanager_says_so(monkeypatch):
    env = _k8s_env(monkeypatch, _refused)
    monkeypatch.setattr(run_eval, "wait_for_alerts", lambda *a, **k: None)
    with pytest.raises(run_eval.EnvCheckError) as info:
        env.wait_alert(run_eval.load_scenario("INC-02"), 1)
    assert "http://localhost:9093" in str(info.value)


def test_reachability_check_names_every_port_forward(monkeypatch):
    def only_tempo_down(request):
        if request.url.port == 3200:
            _refused(request)
        return httpx.Response(200, text="ready")

    env = _k8s_env(monkeypatch, only_tempo_down)
    problem = env.reachability_problem()
    assert "Tempo" in problem and "http://localhost:3200" in problem and "svc/tempo 3200:3100" in problem
    env.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503, text="not ready")))
    assert env.reachability_problem() is None  # an answer, even 503, means the port-forward works


def test_k8s_eval_stops_before_injecting_when_alertmanager_is_unreachable(monkeypatch, tmp_path, approval_key,
                                                                         capsys):
    monkeypatch.setattr(run_eval, "K8sEnv", lambda: _k8s_env(monkeypatch, _am_only_down))
    out = tmp_path / "results"
    code = run_eval.main(["--backend", "k8s", "--runs", "1", "--incidents", "INC-02", "--scripted", str(SCRIPT),
                          "--out-dir", str(out), "--log-dir", str(tmp_path / "logs")])
    printed = capsys.readouterr().out.strip().splitlines()
    assert code == 2 and not out.exists()
    assert len(printed) == 1 and "Alertmanager" in printed[0] and "make port-forward" in printed[0]


def test_one_progress_line_per_run_with_measured_values(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    out, argv, _ = flaky_eval(tmp_path, monkeypatch, "INC-02,INC-11")
    assert run_eval.main(argv) == 0  # --quiet: the agent's own output is hidden, progress is not
    lines = [ln for ln in capsys.readouterr().out.splitlines() if re.match(r"\[\d+/\d+\] ", ln)]
    rows, _, _ = read_result(out)
    assert len(lines) == 2
    first = re.fullmatch(r"\[1/2\] INC-02 run 1/1: correct \((\d+(?:\.\d)?) s, \$([0-9.e-]+)\)", lines[0])
    assert first, lines[0]
    assert float(first.group(2)) == pytest.approx(float(rows[0]["cost_usd"]), rel=0.01)
    assert float(first.group(1)) == pytest.approx(float(rows[0]["run_seconds"]), abs=0.1)
    assert re.fullmatch(r"\[2/2\] INC-11 run 1/1: error \(\d+(?:\.\d)? s\) .*", lines[1]), lines[1]  # no cost: not shown


def test_meta_records_the_dependency_versions(sim_store, approval_key, tmp_path):
    import importlib.metadata
    import platform

    out = tmp_path / "results"
    run_eval.main(["--backend", "sim", "--runs", "1", "--incidents", "INC-02", "--scripted", str(SCRIPT),
                   "--out-dir", str(out), "--log-dir", str(tmp_path / "logs"), "--quiet"])
    _, meta, _ = read_result(out)
    assert meta["python"] == platform.python_version()
    assert meta["versions"] == {"python": platform.python_version(),
                                "anthropic": importlib.metadata.version("anthropic"),
                                "mcp": importlib.metadata.version("mcp")}


def test_dependency_versions_say_when_a_package_is_missing(monkeypatch):
    import importlib.metadata

    def version(name):
        if name == "mcp":
            raise importlib.metadata.PackageNotFoundError(name)
        return "1.2.3"

    monkeypatch.setattr(run_eval.importlib.metadata, "version", version)
    assert run_eval.dependency_versions()["mcp"] == "not installed"
    assert run_eval.dependency_versions()["anthropic"] == "1.2.3"


# ------------------------------------------------------------------ --resume
def interrupted_eval(tmp_path, monkeypatch, keep: int):
    """A 2-incident, 2-run scripted eval that was cut off (computer asleep, process killed) after `keep` runs:
    meta.json still says running and there is no summary."""
    d = run(tmp_path, "--runs", "2")
    lines = (d / "results.csv").read_text(encoding="utf-8").splitlines(keepends=True)
    (d / "results.csv").write_text("".join(lines[:1 + keep]), encoding="utf-8", newline="")
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    for key in ("finished_at", "models_used"):
        meta.pop(key, None)
    (d / "meta.json").write_text(json.dumps({**meta, "status": "running"}), encoding="utf-8")
    (d / "summary.md").unlink()
    monkeypatch.setattr(run_eval, "agent_changed_since", lambda sha: None)
    return d


def resume(tmp_path, d, *extra):
    return run_eval.main(["--backend", "sim", "--runs", "2", "--incidents", "INC-02,INC-11", "--scripted", str(SCRIPT),
                          "--log-dir", str(tmp_path / "logs"), "--resume", str(d), *extra])


def test_resume_runs_only_what_is_missing(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    d = interrupted_eval(tmp_path, monkeypatch, keep=3)
    before = (d / "results.csv").read_text(encoding="utf-8")
    old = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    capsys.readouterr()
    assert resume(tmp_path, d) == 0
    out = capsys.readouterr().out
    assert "[4/4] INC-11 run 2/2" in out and "[3/4]" not in out
    assert (d / "results.csv").read_text(encoding="utf-8").startswith(before)  # the finished runs are not touched
    rows = report.read_rows(d / "results.csv")
    assert [(r["incident"], r["run"]) for r in rows] == [("INC-02", "1"), ("INC-02", "2"), ("INC-11", "1"), ("INC-11", "2")]
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "complete" and meta["started_at"] == old["started_at"] and meta["git_sha"] == old["git_sha"]
    (again,) = meta["resumed"]
    assert again["after_runs"] == 3 and {"at", "git_sha", "git_dirty"} <= set(again)
    summary = (d / "summary.md").read_text(encoding="utf-8")
    assert "status: complete" in summary and "resumed after 3 runs" in summary and "2/4" in summary
    assert "resumed after 3 runs" in report.render_table(d / "results.csv")
    assert len(list((tmp_path / "results").iterdir())) == 1  # no second result directory


def test_resume_keeps_error_rows_as_they_are(sim_store, approval_key, tmp_path, monkeypatch):
    """Running a failed run again until it passes would be picking results."""
    d = interrupted_eval(tmp_path, monkeypatch, keep=3)
    text = (d / "results.csv").read_text(encoding="utf-8").replace(",correct,", ",error,", 1)
    (d / "results.csv").write_text(text, encoding="utf-8", newline="")
    assert resume(tmp_path, d) == 0
    assert [r["score"] for r in report.read_rows(d / "results.csv")][:2] == ["error", "correct"]


@pytest.mark.parametrize("change,word", [
    ({"prompt_sha256": "0"}, "prompt_sha256"), ({"grader_sha256": "0"}, "grader_sha256"),
    ({"answer_keys_sha256": "0"}, "answer_keys_sha256"), ({"runs": 3}, "runs"), ({"model": "other"}, "model"),
    ({"effort": "high"}, "effort"), ({"incidents": ["INC-02"]}, "incidents"), ({"versions": {}}, "versions"),
    ({"status": "complete"}, "complete"),
])
def test_resume_refuses_a_different_eval(sim_store, approval_key, tmp_path, monkeypatch, capsys, change, word):
    d = interrupted_eval(tmp_path, monkeypatch, keep=1)
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    (d / "meta.json").write_text(json.dumps({**meta, **change}), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    assert resume(tmp_path, d) == 2
    assert word in capsys.readouterr().out
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before


def test_resume_refuses_when_the_agent_changed(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    d = interrupted_eval(tmp_path, monkeypatch, keep=1)
    monkeypatch.setattr(run_eval, "agent_changed_since", lambda sha: "agent/loop.py changed since abc")
    assert resume(tmp_path, d) == 2 and "agent/loop.py" in capsys.readouterr().out
    assert run_eval.main(["--backend", "sim", "--resume", str(tmp_path / "nothing"), "--scripted", str(SCRIPT)]) == 2


def test_resume_refuses_a_row_that_was_cut_off(sim_store, approval_key, tmp_path, monkeypatch, capsys):
    d = interrupted_eval(tmp_path, monkeypatch, keep=2)
    text = (d / "results.csv").read_text(encoding="utf-8")
    (d / "results.csv").write_text(text[:-60], encoding="utf-8", newline="")
    assert resume(tmp_path, d) == 2 and "cut off" in capsys.readouterr().out


def test_agent_changed_since_names_the_files(monkeypatch):
    def git(stdout, code=0):
        return lambda argv, **kw: type("R", (), {"returncode": code, "stdout": stdout, "stderr": "fatal: bad object"})()
    monkeypatch.setattr(run_eval.subprocess, "run", git(""))
    assert run_eval.agent_changed_since("a" * 40) is None
    monkeypatch.setattr(run_eval.subprocess, "run", git("agent/loop.py\nsystem.yaml\n"))
    assert "agent/loop.py, system.yaml" in run_eval.agent_changed_since("a" * 40)
    monkeypatch.setattr(run_eval.subprocess, "run", git("", code=128))
    assert "bad object" in run_eval.agent_changed_since("a" * 40)  # cannot tell is not the same as unchanged


def test_a_resumed_eval_can_undo_the_incident_the_interruption_left(sim_store, approval_key, tmp_path, monkeypatch):
    d = interrupted_eval(tmp_path, monkeypatch, keep=3)
    seen = []
    monkeypatch.setattr(run_eval, "health_gate", lambda env, previous, args, say: (seen.append(previous.id), (True, ""))[1])
    assert resume(tmp_path, d) == 0
    assert seen == ["INC-11"]  # the run that was cut off is the first one missing
