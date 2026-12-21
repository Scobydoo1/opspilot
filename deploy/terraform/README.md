# Terraform: cluster add-ons

Installs onto an **existing** kind cluster (`kind create cluster --config
deploy/kind/kind-config.yaml`, context `kind-opspilot`):

- namespaces `opspilot` and `observability`
- Secret `db-credentials` (three random 24-char passwords, never output)
- Secret `opspilot-webhook-token` in `observability`: the bearer token
  Alertmanager sends to the agent webhook, from `TF_VAR_webhook_token`
- Helm releases `kube-prometheus-stack`, `loki`, `promtail`, `tempo`
  (values from `deploy/observability/*.yaml`)
- optional Argo CD (`-var enable_argocd=true`)

```bash
cd deploy/terraform
terraform init
export TF_VAR_webhook_token="$(cd ../.. && python -m agent.dotenv get OPSPILOT_WEBHOOK_TOKEN)"
terraform apply                      # add -var kube_context=... if needed
helm upgrade --install opspilot ../helm/opspilot -n opspilot -f ../helm/opspilot/values-dev.yaml
```

State is local and git-ignored; it contains the generated passwords and the
webhook token, so do not share it.
