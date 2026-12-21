variable "kubeconfig_path" {
  type        = string
  description = "Path to the kubeconfig file."
  default     = "~/.kube/config"
}

variable "kube_context" {
  type        = string
  description = "kubectl context of the kind cluster."
  default     = "kind-opspilot"
}

variable "app_namespace" {
  type    = string
  default = "opspilot"
}

variable "observability_namespace" {
  type    = string
  default = "observability"
}

variable "kube_prometheus_stack_version" {
  type    = string
  default = "67.9.0"
}

variable "loki_version" {
  type    = string
  default = "6.24.0"
}

variable "promtail_version" {
  type    = string
  default = "6.16.6"
}

variable "tempo_version" {
  type    = string
  default = "1.14.0"
}

variable "enable_argocd" {
  type        = bool
  description = "Install Argo CD with its Helm chart."
  default     = false
}

variable "argocd_chart_version" {
  type    = string
  default = "7.7.11"
}

variable "webhook_token" {
  type        = string
  sensitive   = true
  description = "Bearer token Alertmanager sends to the agent webhook: the OPSPILOT_WEBHOOK_TOKEN value from .env. Pass it as TF_VAR_webhook_token; never put it in a file in the repo."

  validation {
    condition     = length(var.webhook_token) >= 16
    error_message = "Set TF_VAR_webhook_token to OPSPILOT_WEBHOOK_TOKEN from .env (generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\")."
  }
}
