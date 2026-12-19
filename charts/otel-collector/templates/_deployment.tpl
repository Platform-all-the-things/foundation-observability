{{- define "otel-collector.deployment" -}}
{{- $dep := include "platform-service.deployment" . | fromYaml -}}
{{- $tpl := $dep.spec.template -}}
{{- $sum := include (print $.Template.BasePath "/configmap.yaml") . | sha256sum -}}
{{- $_ := set $tpl.metadata "annotations" (merge (dict "checksum/config" $sum) ($tpl.metadata.annotations | default dict)) -}}
{{- $vols := list (dict "name" "config" "configMap" (dict "name" (printf "%s-config" (include "platform-service.fullname" .)))) -}}
{{- $_ := set $tpl.spec "volumes" (concat $tpl.spec.volumes $vols) -}}
{{- $c := index $tpl.spec.containers 0 -}}
{{- $_ := set $c "args" (list "--config=/etc/otelcol/config.yaml") -}}
{{- $_ := set $c "ports" (list (dict "name" "http" "containerPort" 4318 "protocol" "TCP") (dict "name" "otlp-grpc" "containerPort" 4317 "protocol" "TCP") (dict "name" "metrics" "containerPort" 8888 "protocol" "TCP") (dict "name" "health" "containerPort" 13133 "protocol" "TCP")) -}}
{{- toYaml $dep -}}
{{- end -}}
