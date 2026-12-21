import csv

import pytest

from evals import manual_baseline as mb


@pytest.fixture
def baseline(tmp_path, monkeypatch):
    monkeypatch.setattr(mb, "STATE", tmp_path / "state.json")
    monkeypatch.delenv("OPSPILOT_BACKEND", raising=False)
    out = tmp_path / "manual-baseline.csv"

    def run(*stop_args):
        assert mb.main(["start", "INC-02"]) == 0
        code = mb.main(["stop", "INC-02", "--category", "bad_deploy", "--component", "orders", "--out", str(out),
                        *stop_args])
        rows = list(csv.DictReader(out.open(encoding="utf-8"))) if out.exists() else []
        return code, rows

    return run, out


def test_rows_record_backend_and_human_model(baseline):
    run, _ = baseline
    code, rows = run()
    assert code == 0 and rows[-1]["backend"] == "k8s" and rows[-1]["model"] == "human"
    assert rows[-1]["score"] == "correct" and rows[-1]["incident"] == "INC-02"
    code, rows = run("--backend", "sim")
    assert code == 0 and [r["backend"] for r in rows] == ["k8s", "sim"]


def test_backend_defaults_to_env(baseline, monkeypatch):
    run, _ = baseline
    monkeypatch.setenv("OPSPILOT_BACKEND", "sim")
    code, rows = run()
    assert code == 0 and rows[-1]["backend"] == "sim" and rows[-1]["model"] == "human"


def test_old_file_without_backend_column_is_not_appended_to(baseline, capsys):
    run, out = baseline
    out.write_text("incident,started_at,seconds,category,component,score,notes\n", encoding="utf-8")
    code, _ = run()
    assert code != 0 and "backend" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == "incident,started_at,seconds,category,component,score,notes\n"
