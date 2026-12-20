output "app_namespace" {
  value = kubernetes_namespace.opspilot.metadata[0].name
}

output "observability_namespace" {
  value = kubernetes_namespace.observability.metadata[0].name
}

output "helm_releases" {
  value = concat(
    [
      helm_release.kube_prometheus_stack.name,
      helm_release.loki.name,
      helm_release.promtail.name,
      helm_release.tempo.name,
    ],
    helm_release.argocd[*].name,
  )
}

# Passwords are intentionally not output. Read them from the cluster:
#   kubectl -n opspilot get secret db-credentials -o jsonpath='{.data.postgres-password}' | base64 -d
output "db_credentials_secret" {
  value = kubernetes_secret.db_credentials.metadata[0].name
}
