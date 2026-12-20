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
