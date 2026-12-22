# Observability stack (namespace `observability`)

Values files in this directory configure four Helm releases. Chart versions
below are the ones pinned in `deploy/terraform/variables.tf`; they were chosen
as known-stable releases, run `helm search repo <chart> --versions` and bump
them if you prefer newer ones.

| Release | Chart | Version |
|---|---|---|
| kube-prometheus-stack | prometheus-community/kube-prometheus-stack | 67.9.0 |
| loki | grafana/loki | 6.24.0 |
| promtail | grafana/promtail | 6.16.6 |
| tempo | grafana/tempo | 1.14.0 |

## Install order

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add grafana https://grafana.github.io/helm-charts
helm repo update
kubectl create namespace observability

# 1. Prometheus operator CRDs (ServiceMonitor, PrometheusRule) come with this chart
helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --version 67.9.0 -n observability -f deploy/observability/kube-prometheus-stack.yaml
# 2. Loki before Promtail and Grafana datasources
helm upgrade --install loki grafana/loki --version 6.24.0 \
  -n observability -f deploy/observability/loki.yaml
helm upgrade --install promtail grafana/promtail --version 6.16.6 \
  -n observability -f deploy/observability/promtail.yaml
helm upgrade --install tempo grafana/tempo --version 1.14.0 \
  -n observability -f deploy/observability/tempo.yaml
```

Install the observability stack **before** the `opspilot` chart: the chart
renders `ServiceMonitor` and `PrometheusRule` objects that need the CRDs.

## Services (for `kubectl port-forward`)

| Component | Service | Port |
|---|---|---|
| Prometheus | `kube-prometheus-stack-prometheus` | 9090 |
| Alertmanager | `kube-prometheus-stack-alertmanager` | 9093 |
| Grafana | `kube-prometheus-stack-grafana` | 80 |
| Loki | `loki` | 3100 |
| Tempo | `tempo` | 3100 (forwarded to local 3200; OTLP 4317 grpc, 4318 http) |

```bash
kubectl -n observability port-forward svc/kube-prometheus-stack-prometheus 9090:9090
kubectl -n observability port-forward svc/kube-prometheus-stack-alertmanager 9093:9093
kubectl -n observability port-forward svc/kube-prometheus-stack-grafana 3000:80
```

Grafana admin password (chart default behaviour, nothing hard-coded):

```bash
kubectl -n observability get secret kube-prometheus-stack-grafana \
  -o jsonpath='{.data.admin-password}' | base64 -d
```

## Alertmanager webhook

Alerts with `namespace="opspilot"` go to the agent at
`http://172.18.0.1:8080/alerts` (the docker network gateway of kind). If your
gateway differs, see the comment in `kube-prometheus-stack.yaml`. Everything else
goes to the `null` receiver.

Alertmanager sends `Authorization: Bearer <token>` with the token from the
Secret `opspilot-webhook-token` (mounted via `alertmanagerSpec.secrets`). Create
it before installing the chart: `make webhook-secret` (part of
`make observability`) copies `OPSPILOT_WEBHOOK_TOKEN` from `.env`, or by hand:

```bash
printf '%s' "$OPSPILOT_WEBHOOK_TOKEN" | kubectl -n observability create secret generic \
  opspilot-webhook-token --from-file=token=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -
```

## Dashboards

`dashboards/generate.py` writes the three Grafana dashboards into
`deploy/helm/opspilot/dashboards/`; the opspilot chart ships them as ConfigMaps
labelled `grafana_dashboard: "1"`, which the Grafana sidecar loads.
