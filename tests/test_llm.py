from types import SimpleNamespace

from agent.llm import FALLBACK_BETA, AnthropicLLM
from agent.pricing import cost_usd


class FakeClient:
    def __init__(self):
        self.kwargs = None
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(content=[], stop_reason="end_turn", usage=SimpleNamespace(input_tokens=1, output_tokens=1))


def test_request_shape_sonnet_with_fallback():
    client = FakeClient()
    AnthropicLLM(model="claude-sonnet-5-5", effort="medium", client=client).create("sys", [{"role": "user", "content": "hi"}], [])
    k = client.kwargs
    assert k["model"] == "claude-sonnet-5-5" and k["tool_choice"] == {"type": "auto"}
    assert k["thinking"] == {"type": "adaptive"} and k["output_config"] == {"effort": "medium"}
    assert k["cache_control"] == {"type": "ephemeral"}
    assert k["betas"] == [FALLBACK_BETA] and k["fallbacks"] == "default"
    assert "temperature" not in k and "budget_tokens" not in str(k)


def test_haiku_has_no_server_fallback():
    client = FakeClient()
    AnthropicLLM(model="claude-haiku-5-5", client=client).create("sys", [], [])
    assert "fallbacks" not in client.kwargs and "betas" not in client.kwargs


def test_model_and_effort_from_env(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("LLM_EFFORT", "high")
    llm = AnthropicLLM(client=FakeClient())
    assert llm.model == "claude-opus-5-5" and llm.effort == "high" and llm.fallbacks is True


def test_cost():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0}
    assert abs(cost_usd("claude-sonnet-5-5", usage) - 3.0) < 1e-9
    assert abs(cost_usd("claude-haiku-5-5", usage) - 0.15) < 1e-9
    assert cost_usd("scripted", usage) is None
