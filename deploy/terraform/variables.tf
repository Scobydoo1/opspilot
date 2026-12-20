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
