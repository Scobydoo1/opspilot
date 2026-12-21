"""The MCP server child gets only the environment it needs (S5)."""

from agent.tool_client import MCPTools, child_environment

SECRETS = {"ANTHROPIC_API_KEY": "sk-ant-api03-x", "OPSPILOT_WEBHOOK_TOKEN": "w", "GITHUB_TOKEN": "g",
           "AWS_SECRET_ACCESS_KEY": "a", "LLM_MODEL": "m", "DATABASE_PASSWORD": "p"}
NEEDED = {"PATH": "/usr/bin", "KUBECONFIG": "/k", "KUBE_CONTEXT": "kind-opspilot", "OPSPILOT_BACKEND": "k8s",
          "OPSPILOT_APPROVAL_KEY": "k", "OPSPILOT_SIM_STATE": ".sim/s.json", "OPSPILOT_NONCE_FILE": "n",
          "PROMETHEUS_URL": "http://p", "LOKI_URL": "http://l", "TEMPO_URL": "http://t",
          "ALERTMANAGER_URL": "http://a", "TOOL_MAX_CHARS": "4000", "IMAGE_TAG": "dev", "HTTPS_PROXY": "http://x"}


def test_child_environment_keeps_what_the_server_needs_and_drops_secrets():
    env = child_environment({**SECRETS, **NEEDED})
    assert env == NEEDED


def test_stdio_passes_the_allowlisted_environment(monkeypatch):
    for k, v in {**SECRETS, **NEEDED}.items():
        monkeypatch.setenv(k, v)
    params = MCPTools.stdio({"OPSPILOT_BACKEND": "sim"})._target
    assert params.env["OPSPILOT_BACKEND"] == "sim" and params.env["KUBECONFIG"] == "/k"
    assert not set(SECRETS) & set(params.env)
