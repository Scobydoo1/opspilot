import csv
import json
from pathlib import Path

from evals import cv_line, report, run_eval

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


def test_report_table_and_readme(sim_store, approval_key, tmp_path):
    d = run(tmp_path)
    table = report.render_table(d / "results.csv")
    assert "backend: sim" in table and "scripted" in table and "| INC-02 |" in table
    readme = tmp_path / "README.md"
    readme.write_text("# x\n\n<!-- EVAL:START -->\nold\n<!-- EVAL:END -->\n\nrest\n", encoding="utf-8")
    report.update_readme(d / "results.csv", readme)
    text = readme.read_text(encoding="utf-8")
    assert "old" not in text and "backend: sim" in text and text.endswith("rest\n")
    assert str(Path("results.csv")) in text or "results.csv" in text


def test_cv_line_cites_sources(sim_store, approval_key, tmp_path, capsys):
    d = run(tmp_path)
    assert cv_line.main([str(d / "results.csv")]) == 0
    out = capsys.readouterr().out
    assert "simulated" in out.lower() and "results.csv" in out and "1/2" in out
