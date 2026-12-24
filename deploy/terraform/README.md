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

The namespaces must not exist yet, so do not run it on a cluster that `make up`
or `make observability` has already set up. To try it next to the main cluster,
use a temporary one (this is how it was tested, with Argo CD, on 2026-12-25). On
a 16 GB laptop, stop the main cluster first (`docker stop opspilot-control-plane`):

```bash
kind create cluster --name opspilot-iac --config ../kind/kind-config.yaml
terraform apply -var kube_context=kind-opspilot-iac -var enable_argocd=true
```

State is local and git-ignored; it contains the generated passwords and the
webhook token, so do not share it.
