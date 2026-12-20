{{- define "grafana.deployment" -}}
{{- $secret := .Values.auth.adminPasswordSecret.name -}}
{{- if and (not $secret) (ne .Values.global.environment "local") -}}
{{- fail "auth.adminPasswordSecret.name is required outside the local environment (create a Secret with the admin password and pass its name)" -}}
{{- end -}}
{{- $dep := include "platform-service.deployment" . | fromYaml -}}
{{- $tpl := $dep.spec.template -}}
{{- $sum := (cat (include (print $.Template.BasePath "/configmap-provisioning.yaml") .) (include (print $.Template.BasePath "/configmap-dashboards.yaml") .)) | sha256sum -}}
{{- $_ := set $tpl.metadata "annotations" (merge (dict "checksum/config" $sum) ($tpl.metadata.annotations | default dict)) -}}
{{- $fn := include "platform-service.fullname" . -}}
{{- $vols := list (dict "name" "provisioning" "configMap" (dict "name" (printf "%s-provisioning" $fn) "items" (list (dict "key" "datasources.yaml" "path" "datasources/datasources.yaml") (dict "key" "dashboards.yaml" "path" "dashboards/dashboards.yaml")))) (dict "name" "dashboards" "configMap" (dict "name" (printf "%s-dashboards" $fn))) (dict "name" "data" "emptyDir" (dict "sizeLimit" .Values.dataVolumeSizeLimit)) -}}
{{- $_ := set $tpl.spec "volumes" (concat $tpl.spec.volumes $vols) -}}
{{- $c := index $tpl.spec.containers 0 -}}
{{- $env := $c.env -}}
{{- if $secret -}}
{{- $env = append $env (dict "name" "GF_SECURITY_ADMIN_PASSWORD" "valueFrom" (dict "secretKeyRef" (dict "name" $secret "key" .Values.auth.adminPasswordSecret.key))) -}}
{{- else -}}
{{- $env = concat $env (list (dict "name" "GF_AUTH_ANONYMOUS_ENABLED" "value" "true") (dict "name" "GF_AUTH_ANONYMOUS_ORG_ROLE" "value" "Viewer") (dict "name" "GF_AUTH_DISABLE_LOGIN_FORM" "value" "true")) -}}
{{- end -}}
{{- $_ := set $c "env" $env -}}
{{- toYaml $dep -}}
{{- end -}}
