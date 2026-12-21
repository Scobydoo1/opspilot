import pytest

from agent.dotenv import load_dotenv


def test_reads_key_values_and_skips_comments_and_empty_values(tmp_path, monkeypatch):
    for k in ("OPS_A", "OPS_B", "OPS_EMPTY", "OPS_QUOTED"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text("# comment\nOPS_A=1\n\nOPS_B = two \nOPS_EMPTY=\nOPS_QUOTED=\"q v\"\nnot a pair\n", encoding="utf-8")
    load_dotenv(env)
    import os
    assert os.environ["OPS_A"] == "1"
    assert os.environ["OPS_B"] == "two"
    assert os.environ["OPS_QUOTED"] == "q v"
    assert "OPS_EMPTY" not in os.environ  # an empty value must not shadow an `ant auth login` profile


def test_real_environment_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_A", "real")
    env = tmp_path / ".env"
    env.write_text("OPS_A=file\n", encoding="utf-8")
    load_dotenv(env)
    import os
    assert os.environ["OPS_A"] == "real"


def test_missing_file_is_fine(tmp_path):
    load_dotenv(tmp_path / "nope.env")


class _Loaded(Exception):
    pass


def _boom(*_a, **_k):
    raise _Loaded


@pytest.mark.parametrize("module", ["agent.cli", "evals.run_eval"])
def test_entry_points_read_dotenv_before_parsing(module, monkeypatch):
    import importlib
    mod = importlib.import_module(module)
    monkeypatch.setattr(mod, "load_dotenv", _boom)
    with pytest.raises(_Loaded):
        mod.main(["--help"])


def test_get_value_prefers_the_environment(tmp_path, monkeypatch, capsys):
    from agent.dotenv import get_value, main

    env = tmp_path / ".env"
    env.write_text("OPS_TOKEN=from-file\n", encoding="utf-8")
    monkeypatch.delenv("OPS_TOKEN", raising=False)
    assert get_value("OPS_TOKEN", env) == "from-file"
    assert get_value("OPS_NOPE", env) == ""
    monkeypatch.setenv("OPS_TOKEN", "from-env")
    assert get_value("OPS_TOKEN", env) == "from-env"
    monkeypatch.chdir(tmp_path)
    assert main(["get", "OPS_TOKEN"]) == 0 and capsys.readouterr().out == "from-env"
