{{/* Library deployment plus: config checksum (rolls pods on config change), the config volume,
     the data volume with a size cap, and Prometheus flags built from values. */}}
{{- define "prometheus.deployment" -}}
{{- $dep := include "platform-service.deployment" . | fromYaml -}}
{{- $tpl := $dep.spec.template -}}
{{- $sum := include (print $.Template.BasePath "/configmap.yaml") . | sha256sum -}}
{{- $_ := set $tpl.metadata "annotations" (merge (dict "checksum/config" $sum) ($tpl.metadata.annotations | default dict)) -}}
{{- $vols := list (dict "name" "config" "configMap" (dict "name" (printf "%s-config" (include "platform-service.fullname" .)))) (dict "name" "data" "emptyDir" (dict "sizeLimit" .Values.dataVolumeSizeLimit)) -}}
{{- if .Values.platformApps -}}
{{- range .Values.platformApps -}}
{{- if .bearerTokenSecret.name -}}
{{- $vols = append $vols (dict "name" (printf "token-%s" .name) "secret" (dict "secretName" .bearerTokenSecret.name "items" (list (dict "key" .bearerTokenSecret.key "path" "token")))) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $_ := set $tpl.spec "volumes" (concat $tpl.spec.volumes $vols) -}}
{{- $c := index $tpl.spec.containers 0 -}}
{{- $mounts := $c.volumeMounts -}}
{{- range .Values.platformApps -}}
{{- if .bearerTokenSecret.name -}}
{{- $mounts = append $mounts (dict "name" (printf "token-%s" .name) "mountPath" (printf "/etc/prometheus-secrets/%s" .name) "readOnly" true) -}}
{{- end -}}
{{- end -}}
{{- $_ := set $c "volumeMounts" $mounts -}}
{{- $_ := set $c "args" (list "--config.file=/etc/prometheus/prometheus.yml" "--storage.tsdb.path=/prometheus" (printf "--storage.tsdb.retention.time=%s" .Values.retention.time) (printf "--storage.tsdb.retention.size=%s" .Values.retention.size) "--web.enable-remote-write-receiver" "--enable-feature=exemplar-storage") -}}
{{- toYaml $dep -}}
{{- end -}}
