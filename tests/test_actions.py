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
        apply_op(state, {"op": "set_image", "target": "orders", "tag": "buggy"})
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
