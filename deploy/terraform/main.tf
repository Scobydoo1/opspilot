resource "kubernetes_namespace" "opspilot" {
  metadata {
    name = var.app_namespace
  }
}

resource "kubernetes_namespace" "observability" {
  metadata {
    name = var.observability_namespace
  }
}

# Random passwords live only in Terraform state (local, git-ignored) and in the
# cluster Secret. They are never written to a file in the repo.
resource "random_password" "postgres" {
  length  = 24
  special = false
}

resource "random_password" "orders" {
  length  = 24
  special = false
}

resource "random_password" "payments" {
  length  = 24
  special = false
}

resource "kubernetes_secret" "db_credentials" {
  metadata {
    name      = "db-credentials"
    namespace = kubernetes_namespace.opspilot.metadata[0].name
  }
  data = {
    "postgres-password" = random_password.postgres.result
    "orders-password"   = random_password.orders.result
    "payments-password" = random_password.payments.result
  }
}

# Bearer token Alertmanager sends to the agent webhook (mounted through
# alertmanager.alertmanagerSpec.secrets). Same value as OPSPILOT_WEBHOOK_TOKEN in
# .env; it comes from TF_VAR_webhook_token and lives only in the local state and
# the cluster.
resource "kubernetes_secret" "webhook_token" {
  metadata {
    name      = "opspilot-webhook-token"
    namespace = kubernetes_namespace.observability.metadata[0].name
  }
  data = {
    token = var.webhook_token
  }
}

resource "helm_release" "kube_prometheus_stack" {
  name       = "kube-prometheus-stack"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "kube-prometheus-stack"
  version    = var.kube_prometheus_stack_version
  namespace  = kubernetes_namespace.observability.metadata[0].name
  values     = [file("${path.module}/../observability/kube-prometheus-stack.yaml")]
  timeout    = 900
  depends_on = [kubernetes_secret.webhook_token]
}

resource "helm_release" "loki" {
  name       = "loki"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "loki"
  version    = var.loki_version
  namespace  = kubernetes_namespace.observability.metadata[0].name
  values     = [file("${path.module}/../observability/loki.yaml")]
  timeout    = 600
}

resource "helm_release" "promtail" {
  name       = "promtail"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "promtail"
  version    = var.promtail_version
  namespace  = kubernetes_namespace.observability.metadata[0].name
  values     = [file("${path.module}/../observability/promtail.yaml")]
  depends_on = [helm_release.loki]
}

resource "helm_release" "tempo" {
  name       = "tempo"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "tempo"
  version    = var.tempo_version
  namespace  = kubernetes_namespace.observability.metadata[0].name
  values     = [file("${path.module}/../observability/tempo.yaml")]
}

resource "helm_release" "argocd" {
  count            = var.enable_argocd ? 1 : 0
  name             = "argocd"
  repository       = "https://argoproj.github.io/argo-helm"
  chart            = "argo-cd"
  version          = var.argocd_chart_version
  namespace        = "argocd"
  create_namespace = true
}
