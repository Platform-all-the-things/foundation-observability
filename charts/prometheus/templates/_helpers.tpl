{{/* Copies the pod's org labels and common identity onto every scraped series. */}}
{{- define "prometheus.podLabelRelabels" -}}
- source_labels: [__meta_kubernetes_namespace]
  target_label: namespace
- source_labels: [__meta_kubernetes_pod_name]
  target_label: pod
- source_labels: [__meta_kubernetes_pod_label_app_kubernetes_io_name]
  target_label: service
- source_labels: [__meta_kubernetes_pod_label_org_profile]
  target_label: org_profile
- source_labels: [__meta_kubernetes_pod_label_org_owner]
  target_label: org_owner
- source_labels: [__meta_kubernetes_pod_label_org_repo]
  target_label: org_repo
{{- end -}}
