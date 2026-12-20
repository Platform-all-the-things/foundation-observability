{{- define "inventory-drift-exporter.deployment" -}}
{{- $dep := include "platform-service.deployment" . | fromYaml -}}
{{- $tpl := $dep.spec.template -}}
{{- $sum := include (print $.Template.BasePath "/configmap.yaml") . | sha256sum -}}
{{- $_ := set $tpl.metadata "annotations" (merge (dict "checksum/config" $sum) ($tpl.metadata.annotations | default dict)) -}}
{{- $dataCm := .Values.inventory.existingConfigMap | default (printf "%s-data" (include "platform-service.fullname" .)) -}}
{{- $promptsCm := .Values.inventory.existingPromptsConfigMap | default (printf "%s-prompts" (include "platform-service.fullname" .)) -}}
{{- $vols := list
    (dict "name" "app" "configMap" (dict "name" (printf "%s-app" (include "platform-service.fullname" .))))
    (dict "name" "inventory-data" "configMap" (dict "name" $dataCm))
    (dict "name" "inventory-prompts" "configMap" (dict "name" $promptsCm))
-}}
{{- $_ := set $tpl.spec "volumes" (concat $tpl.spec.volumes $vols) -}}
{{- $c := index $tpl.spec.containers 0 -}}
{{- $_ := set $c "command" (list "python3" "-I" "/app/exporter.py") -}}
{{- $env := concat $c.env (list
    (dict "name" "PORT" "value" (toString .Values.containerPort))
    (dict "name" "POLL_SECONDS" "value" (toString .Values.inventory.pollSeconds))
    (dict "name" "INVENTORY_EXPECTED_PATH" "value" .Values.inventory.expectedPath)
    (dict "name" "INVENTORY_OBSERVED_PATH" "value" .Values.inventory.observedPath)
    (dict "name" "INVENTORY_PROMPTS_DIR" "value" .Values.inventory.promptsDir)
    (dict "name" "PYTHONDONTWRITEBYTECODE" "value" "1")
) -}}
{{- $_ := set $c "env" $env -}}
{{- toYaml $dep -}}
{{- end -}}
