{{- define "alertmanager.deployment" -}}
{{- $dep := include "platform-service.deployment" . | fromYaml -}}
{{- $tpl := $dep.spec.template -}}
{{- $sum := include (print $.Template.BasePath "/configmap.yaml") . | sha256sum -}}
{{- $_ := set $tpl.metadata "annotations" (merge (dict "checksum/config" $sum) ($tpl.metadata.annotations | default dict)) -}}
{{- $vols := list (dict "name" "config" "configMap" (dict "name" (printf "%s-config" (include "platform-service.fullname" .)))) (dict "name" "data" "emptyDir" (dict "sizeLimit" .Values.dataVolumeSizeLimit)) -}}
{{- $_ := set $tpl.spec "volumes" (concat $tpl.spec.volumes $vols) -}}
{{- $c := index $tpl.spec.containers 0 -}}
{{- $_ := set $c "args" (list "--config.file=/etc/alertmanager/alertmanager.yml" "--storage.path=/alertmanager" "--web.listen-address=:9093" "--cluster.listen-address=") -}}
{{- toYaml $dep -}}
{{- end -}}
