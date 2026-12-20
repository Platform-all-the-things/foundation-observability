{{- define "delivery-exporter.deployment" -}}
{{- $dep := include "platform-service.deployment" . | fromYaml -}}
{{- $tpl := $dep.spec.template -}}
{{- $sum := include (print $.Template.BasePath "/configmap.yaml") . | sha256sum -}}
{{- $_ := set $tpl.metadata "annotations" (merge (dict "checksum/config" $sum) ($tpl.metadata.annotations | default dict)) -}}
{{- $vols := list (dict "name" "app" "configMap" (dict "name" (printf "%s-app" (include "platform-service.fullname" .)))) -}}
{{- $_ := set $tpl.spec "volumes" (concat $tpl.spec.volumes $vols) -}}
{{- $c := index $tpl.spec.containers 0 -}}
{{- $_ := set $c "command" (list "python3" "-I" "/app/exporter.py") -}}
{{- $env := concat $c.env (list (dict "name" "GITHUB_ORG" "value" .Values.github.org) (dict "name" "POLL_SECONDS" "value" (toString .Values.github.pollSeconds)) (dict "name" "LOOKBACK_DAYS" "value" (toString .Values.github.lookbackDays)) (dict "name" "PYTHONDONTWRITEBYTECODE" "value" "1")) -}}
{{- if .Values.github.tokenSecret.name -}}
{{- $env = append $env (dict "name" "GITHUB_TOKEN" "valueFrom" (dict "secretKeyRef" (dict "name" .Values.github.tokenSecret.name "key" .Values.github.tokenSecret.key))) -}}
{{- end -}}
{{- $_ := set $c "env" $env -}}
{{- toYaml $dep -}}
{{- end -}}
