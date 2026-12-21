import pytest

from mcp_server.backends.sim import SimBackend
from mcp_server.tokens import NonceRegistry, mint
from mcp_server.tools.actions import make_action_tools
from simcluster.ops import apply_op
from simcluster.state import spec_view


@pytest.fixture
def actions(sim_store, approval_key):
    backend = SimBackend(sim_store)
    return make_action_tools(backend, key=approval_key, registry=NonceRegistry())


def test_action_tool_names(actions):
    assert set(actions) == {"restart", "rollback", "scale"}


@pytest.mark.parametrize("name,args", [
    ("restart", {"deployment": "orders"}),
    ("rollback", {"deployment": "orders", "revision": 1}),
    ("scale", {"deployment": "orders", "replicas": 2}),
])
def test_refuses_without_or_with_bad_token(actions, sim_store, name, args):
    before = spec_view(sim_store.load())
    for token in ("", "not-a-token", mint(name, {**args, "deployment": "payments"}, "test-approval-key-0123456789abcdef")):
        out = actions[name](**args, approval_token=token)
        assert out.startswith("REFUSED"), out
    assert spec_view(sim_store.load()) == before


def test_rollback_with_valid_token(actions, sim_store, approval_key):
    with sim_store.mutate() as state:
        apply_op(state, {"op": "set_image", "target": "orders", "tag": "1.1.0"})
    args = {"deployment": "orders", "revision": 1}
    out = actions["rollback"](**args, approval_token=mint("rollback", args, approval_key))
    assert "rolled back" in out
    assert sim_store.load().workloads["orders"].image_tag == "dev"


def test_token_is_single_use(actions, approval_key):
    args = {"deployment": "orders", "replicas": 2}
    token = mint("scale", args, approval_key)
    assert "scaled" in actions["scale"](**args, approval_token=token)
    assert actions["scale"](**args, approval_token=token).startswith("REFUSED")


@pytest.mark.parametrize("args", [
    {"deployment": "kube-dns", "replicas": 2},
    {"deployment": "orders", "replicas": 0},
    {"deployment": "orders", "replicas": 6},
])
def test_scale_limits_even_with_valid_token(actions, sim_store, approval_key, args):
    before = spec_view(sim_store.load())
    out = actions["scale"](**args, approval_token=mint("scale", args, approval_key))
    assert out.startswith("REFUSED")
    assert spec_view(sim_store.load()) == before


def test_restart_target_allowlist(actions, approval_key):
    args = {"deployment": "trafficgen"}
    assert actions["restart"](**args, approval_token=mint("restart", args, approval_key)).startswith("REFUSED")


# ------------------------------------------------------------------ postgres: scale to exactly 1, nothing else
@pytest.mark.parametrize("name,args", [
    ("scale", {"deployment": "postgres", "replicas": 2}),
    ("scale", {"deployment": "postgres", "replicas": 5}),
    ("restart", {"deployment": "postgres"}),
    ("rollback", {"deployment": "postgres", "revision": 0}),
])
def test_postgres_only_scales_to_one_even_with_valid_token(actions, sim_store, approval_key, name, args):
    before = spec_view(sim_store.load())
    out = actions[name](**args, approval_token=mint(name, args, approval_key))
    assert out.startswith("REFUSED") and "postgres" in out, out
    assert spec_view(sim_store.load()) == before


def test_postgres_scale_to_one_runs(actions, sim_store, approval_key):
    with sim_store.mutate() as state:
        apply_op(state, {"op": "scale", "target": "postgres", "replicas": 0})
    args = {"deployment": "postgres", "replicas": 1}
    assert "scaled" in actions["scale"](**args, approval_token=mint("scale", args, approval_key))
    assert sim_store.load().workloads["postgres"].replicas == 1


@pytest.mark.parametrize("tool,args,words", [
    ("scale", {"deployment": "postgres", "replicas": 3}, ("exactly 1", "volume")),
    ("restart", {"deployment": "postgres"}, ("restart", "scale to 1")),
    ("rollback", {"deployment": "postgres", "revision": 1}, ("rollback", "scale to 1")),
])
def test_postgres_refusal_says_why(tool, args, words):
    from mcp_server.tools.actions import check_limits

    reason = check_limits(tool, args)
    assert reason and all(w in reason for w in words), reason


# ------------------------------------------------------------------ a backend that raises (L9)
class BrokenBackend:
    def restart(self, deployment):
        raise FileNotFoundError("[WinError 2] kubectl not found")

    def rollback(self, deployment, revision):
        import subprocess
        raise subprocess.TimeoutExpired(["kubectl", "rollout", "undo"], 60)

    def scale(self, deployment, replicas):
        raise RuntimeError("boom\nsecond line")


@pytest.mark.parametrize("name,args,detail", [
    ("restart", {"deployment": "orders"}, "kubectl not found"),
    ("rollback", {"deployment": "orders", "revision": 1}, "timed out"),
    ("scale", {"deployment": "orders", "replicas": 2}, "boom"),
])
def test_an_action_that_raises_returns_an_error_line(approval_key, name, args, detail):
    actions = make_action_tools(BrokenBackend(), key=approval_key, registry=NonceRegistry())
    token = mint(name, args, approval_key)
    out = actions[name](**args, approval_token=token)
    assert out.startswith(f"error: {name} failed: ") and detail in out and "\n" not in out
    assert actions[name](**args, approval_token=token).startswith("REFUSED")  # the token stays used up
