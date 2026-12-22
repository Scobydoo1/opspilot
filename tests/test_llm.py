from pathlib import Path
from types import SimpleNamespace

from agent.dotenv import read_dotenv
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


def test_the_default_model_is_the_cheap_one():
    """Nobody pays for a bigger model by forgetting --model: the code and .env.example both say Haiku."""
    assert AnthropicLLM(client=FakeClient()).model == "claude-haiku-5-5"
    example = read_dotenv(Path(__file__).resolve().parents[1] / ".env.example")
    assert example["LLM_MODEL"] == example["EVAL_MODEL"] == "claude-haiku-5-5"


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


# ------------------------------------------------------------------ credentials preflight (L3, U2)
import pytest  # noqa: E402

from agent.llm import CredentialsError  # noqa: E402


class AuthenticationError(Exception):
    pass


class NotFoundError(Exception):
    pass


class ModelsClient(FakeClient):
    """models.retrieve answers or raises; with_options is recorded. No network."""

    def __init__(self, exc=None):
        super().__init__()
        self.exc, self.retrieved, self.options = exc, [], None
        self.models = SimpleNamespace(retrieve=self.retrieve)

    def with_options(self, **options):
        self.options = options
        return self

    def retrieve(self, model_id):
        self.retrieved.append(model_id)
        if self.exc:
            raise self.exc
        return SimpleNamespace(id=model_id)


def test_preflight_retrieves_the_configured_model():
    client = ModelsClient()
    AnthropicLLM(model="claude-haiku-5-5", client=client).preflight()
    assert client.retrieved == ["claude-haiku-5-5"] and client.options["max_retries"] <= 1


@pytest.mark.parametrize("exc,hint", [
    (AuthenticationError("invalid x-api-key"), "ant auth login"),
    (TypeError('Could not resolve authentication method. Expected either api_key or auth_token to be set.'),
     "ANTHROPIC_API_KEY"),
    (NotFoundError("model: claude-nope"), "LLM_MODEL"),
])
def test_preflight_failure_is_one_clear_line(exc, hint):
    with pytest.raises(CredentialsError) as info:
        AnthropicLLM(model="claude-haiku-5-5", client=ModelsClient(exc)).preflight()
    msg = str(info.value)
    assert "\n" not in msg and hint in msg and "claude-haiku-5-5" in msg and type(exc).__name__ in msg


def test_preflight_message_is_redacted():
    with pytest.raises(CredentialsError) as info:
        AnthropicLLM(model="m", client=ModelsClient(AuthenticationError("bad key sk-ant-api03-SECRETSECRET"))).preflight()
    assert "SECRET" not in str(info.value)
