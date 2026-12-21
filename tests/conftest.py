import pytest

from simcluster.state import SimStore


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
