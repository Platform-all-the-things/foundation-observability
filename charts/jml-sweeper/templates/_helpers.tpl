{{- define "jml-sweeper.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "jml-sweeper.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "jml-sweeper.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "jml-sweeper.labels" -}}
app.kubernetes.io/name: {{ include "jml-sweeper.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
org.profile: {{ .Values.global.org.profile | quote }}
org.owner: {{ .Values.global.org.owner | quote }}
org.repo: {{ .Values.global.org.repo | quote }}
{{- end -}}

{{- define "jml-sweeper.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "jml-sweeper.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "jml-sweeper.image" -}}
{{- if or (not .Values.image.digest) (eq .Values.image.tag "latest") -}}
{{- fail "image.digest must be pinned and image.tag must not be latest" -}}
{{- end -}}
{{- printf "%s:%s@%s" .Values.image.repository .Values.image.tag .Values.image.digest -}}
{{- end -}}
