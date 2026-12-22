from pathlib import Path

import pytest

import agent.dotenv
from simcluster.state import SimStore

ROOT = Path(__file__).resolve().parents[1]
_real_read_dotenv = agent.dotenv.read_dotenv


@pytest.fixture(autouse=True)
def no_developer_dotenv(monkeypatch):
    """Tests see the same environment on every machine and in CI: the developer's .env is not read,
    and every setting .env.example documents is removed from the environment (fixtures set what a test
    needs). Without this, a token in a local .env made webhook tests pass locally and fail in CI."""
    for key in _example_keys():
        monkeypatch.delenv(key, raising=False)

    def read_dotenv(path=".env"):
        if Path(path).resolve() == (ROOT / ".env").resolve():
            return {}
        return _real_read_dotenv(path)

    monkeypatch.setattr(agent.dotenv, "read_dotenv", read_dotenv)


def _example_keys() -> set[str]:
    """Every KEY= in .env.example, including the ones with no example value."""
    keys = set()
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip().lstrip("#").strip()
        if "=" in line and line.split("=", 1)[0].replace("_", "").isalnum() and line.split("=", 1)[0].isupper():
            keys.add(line.split("=", 1)[0])
    return keys


@pytest.fixture
def sim_store(tmp_path, monkeypatch):
    """A fresh simulated cluster stored in a temp file."""
    path = tmp_path / "state.json"
    monkeypatch.setenv("OPSPILOT_SIM_STATE", str(path))
    store = SimStore(path)
    store.reset()
    return store


@pytest.fixture
def approval_key(monkeypatch):
    key = "test-approval-key-0123456789abcdef"
    monkeypatch.setenv("OPSPILOT_APPROVAL_KEY", key)
    return key


@pytest.fixture(autouse=True)
def no_real_anthropic_client(monkeypatch):
    """No test may reach the Claude API: a real client cannot even be built. Tests pass a fake client or
    monkeypatch AnthropicLLM."""
    import anthropic

    def refuse(*args, **kwargs):
        raise RuntimeError("tests must not create a real Anthropic client (no network in tests)")

    monkeypatch.setattr(anthropic, "Anthropic", refuse)
