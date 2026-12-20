{{/* Labels shared by every pod and selector of workload $name */}}
{{- define "opspilot.selectorLabels" -}}
app: {{ . }}
app.kubernetes.io/name: {{ . }}
app.kubernetes.io/part-of: opspilot
{{- end }}

{{/* Full image reference: <registry>/opspilot-<svc>:<tag> */}}
{{- define "opspilot.image" -}}
{{- $root := .root -}}
{{- if $root.Values.image.registry -}}
{{ $root.Values.image.registry }}/opspilot-{{ .name }}:{{ $root.Values.image.tag }}
{{- else -}}
opspilot-{{ .name }}:{{ $root.Values.image.tag }}
{{- end -}}
{{- end }}
