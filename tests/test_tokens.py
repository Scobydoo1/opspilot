import pytest

from mcp_server.tokens import InvalidToken, NonceRegistry, mint, verify

KEY = "k" * 32
ARGS = {"deployment": "orders", "revision": 1}


def test_mint_and_verify():
    token = mint("rollback", ARGS, KEY)
    payload = verify(token, "rollback", dict(ARGS), KEY, registry=NonceRegistry())
    assert payload["tool"] == "rollback" and payload["args"] == ARGS


@pytest.mark.parametrize("tool,args,key", [
    ("restart", ARGS, KEY),                                     # other tool
    ("rollback", {"deployment": "orders", "revision": 2}, KEY),  # other args
    ("rollback", ARGS, "x" * 32),                               # other key
])
def test_token_bound_to_tool_args_and_key(tool, args, key):
    token = mint("rollback", ARGS, KEY)
    with pytest.raises(InvalidToken):
        verify(token, tool, args, key, registry=NonceRegistry())


def test_expired_token():
    token = mint("rollback", ARGS, KEY, ttl_s=120, now=1000)
    with pytest.raises(InvalidToken, match="expired"):
        verify(token, "rollback", ARGS, KEY, registry=NonceRegistry(), now=1121)


def test_single_use():
    reg = NonceRegistry()
    token = mint("rollback", ARGS, KEY)
    verify(token, "rollback", ARGS, KEY, registry=reg)
    with pytest.raises(InvalidToken, match="already used"):
        verify(token, "rollback", ARGS, KEY, registry=reg)


def test_single_use_survives_process_restart(tmp_path):
    path = tmp_path / "nonces.json"
    token = mint("rollback", ARGS, KEY)
    verify(token, "rollback", ARGS, KEY, registry=NonceRegistry(path))
    with pytest.raises(InvalidToken):
        verify(token, "rollback", ARGS, KEY, registry=NonceRegistry(path))


@pytest.mark.parametrize("token", ["", "garbage", "a.b", "e30.deadbeef"])
def test_malformed_tokens(token):
    with pytest.raises(InvalidToken):
        verify(token, "rollback", ARGS, KEY, registry=NonceRegistry())


def test_missing_key_refuses():
    with pytest.raises(InvalidToken, match="key"):
        mint("rollback", ARGS, "")
