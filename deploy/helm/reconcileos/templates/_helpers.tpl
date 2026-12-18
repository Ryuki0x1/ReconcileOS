{{/*
Expand the name of the chart.
*/}}
{{- define "reconcileos.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "reconcileos.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "reconcileos.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "reconcileos.labels" -}}
helm.sh/chart: {{ include "reconcileos.chart" . }}
{{ include "reconcileos.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels shared by release pods and services.
*/}}
{{- define "reconcileos.selectorLabels" -}}
app.kubernetes.io/name: {{ include "reconcileos.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Service account used by API runtime pods.
*/}}
{{- define "reconcileos.apiServiceAccountName" -}}
{{- if .Values.serviceAccount.api.create }}
{{- default (printf "%s-api" (include "reconcileos.fullname" .)) .Values.serviceAccount.api.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.api.name }}
{{- end }}
{{- end }}

{{/*
Service account used by migration hook pods. Always separate from the API.
*/}}
{{- define "reconcileos.migratorServiceAccountName" -}}
{{- if .Values.serviceAccount.migrator.create }}
{{- default (printf "%s-migrator" (include "reconcileos.fullname" .)) .Values.serviceAccount.migrator.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.migrator.name }}
{{- end }}
{{- end }}

{{/*
Name of the pre-created Secret containing runtime/API/ERP credentials.
*/}}
{{- define "reconcileos.runtimeSecretName" -}}
{{- if .Values.secrets.runtimeExistingSecret }}
{{- .Values.secrets.runtimeExistingSecret }}
{{- else }}
{{- printf "%s-runtime-secrets" (include "reconcileos.fullname" .) }}
{{- end }}
{{- end }}

{{/*
Name of the pre-created Secret containing migration/DDL credentials.
*/}}
{{- define "reconcileos.migratorSecretName" -}}
{{- if .Values.secrets.migratorExistingSecret }}
{{- .Values.secrets.migratorExistingSecret }}
{{- else }}
{{- printf "%s-migrator-secrets" (include "reconcileos.fullname" .) }}
{{- end }}
{{- end }}

{{/*
Base URL of the Legacy ERP Service.
*/}}
{{- define "reconcileos.erpBaseUrl" -}}
{{- printf "http://%s-erp:8001" (include "reconcileos.fullname" .) }}
{{- end }}

{{/*
Defense-in-depth validation for invariants that Helm's values schema cannot
express (cross-property inequality) or that need clear operator errors. Include
in at least one always-rendered template so it runs on every render.
*/}}
{{- define "reconcileos.validate" -}}
{{- $apiSA := include "reconcileos.apiServiceAccountName" . -}}
{{- $migratorSA := include "reconcileos.migratorServiceAccountName" . -}}
{{- $runtimeSecret := include "reconcileos.runtimeSecretName" . -}}
{{- $migratorSecret := include "reconcileos.migratorSecretName" . -}}
{{- $k8sNameRegex := "^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$" -}}
{{- if or (not (le (len $apiSA) 253)) (not (regexMatch $k8sNameRegex $apiSA)) -}}
{{- fail (printf "reconcileos: apiServiceAccountName must be a valid Kubernetes DNS-1123 subdomain name of at most 253 characters (got %q)" $apiSA) -}}
{{- end -}}
{{- if or (not (le (len $migratorSA) 253)) (not (regexMatch $k8sNameRegex $migratorSA)) -}}
{{- fail (printf "reconcileos: migratorServiceAccountName must be a valid Kubernetes DNS-1123 subdomain name of at most 253 characters (got %q)" $migratorSA) -}}
{{- end -}}
{{- if or (not (le (len $runtimeSecret) 253)) (not (regexMatch $k8sNameRegex $runtimeSecret)) -}}
{{- fail (printf "reconcileos: runtimeExistingSecret must be a valid Kubernetes DNS-1123 subdomain name of at most 253 characters (got %q)" $runtimeSecret) -}}
{{- end -}}
{{- if or (not (le (len $migratorSecret) 253)) (not (regexMatch $k8sNameRegex $migratorSecret)) -}}
{{- fail (printf "reconcileos: migratorExistingSecret must be a valid Kubernetes DNS-1123 subdomain name of at most 253 characters (got %q)" $migratorSecret) -}}
{{- end -}}
{{- if eq $apiSA $migratorSA -}}
{{- fail (printf "reconcileos: apiServiceAccountName and migratorServiceAccountName must differ (both resolve to %q)" $apiSA) -}}
{{- end -}}
{{- if eq $runtimeSecret $migratorSecret -}}
{{- fail (printf "reconcileos: runtimeExistingSecret and migratorExistingSecret must differ (both resolve to %q)" $runtimeSecret) -}}
{{- end -}}
{{- $forbiddenRuntimeKeys := list .Values.secrets.migratorDatabaseUrlKey .Values.secrets.checkpointDdlDatabaseUrlKey .Values.secrets.postgresPasswordKey .Values.secrets.migratorPasswordKey .Values.secrets.appPasswordKey .Values.secrets.checkpointPasswordKey "DATABASE_URL_MIGRATOR" "DATABASE_URL_CHECKPOINT_DDL" "POSTGRES_PASSWORD" "MIGRATOR_DB_PASSWORD" "APP_DB_PASSWORD" "CHECKPOINT_DB_PASSWORD" -}}
{{- range $key := list .Values.secrets.runtimeDatabaseUrlKey .Values.secrets.checkpointDatabaseUrlKey .Values.secrets.jwtSecretKey .Values.secrets.legacyErpApiKey .Values.secrets.azureOpenAiApiKey .Values.secrets.langsmithApiKey .Values.webhooks.tenantSecretsKey .Values.webhooks.supplierAttestingTenantIdsKey -}}
{{- if has $key $forbiddenRuntimeKeys -}}
{{- fail (printf "reconcileos: runtime Secret key %q collides with a migrator/bootstrap key" $key) -}}
{{- end -}}
{{- end -}}
{{- if ne (int .Values.replicaCount.erp) 1 -}}
{{- fail (printf "reconcileos: replicaCount.erp must be 1 (got %v)" .Values.replicaCount.erp) -}}
{{- end -}}
{{- if not .Values.langgraph.strictMsgpack -}}
{{- fail "reconcileos: langgraph.strictMsgpack must be true" -}}
{{- end -}}
{{- if and (eq .Values.appEnv "prod") .Values.demoMode -}}
{{- fail "reconcileos: demoMode must be false when appEnv is prod" -}}
{{- end -}}
{{- if and (eq .Values.appEnv "prod") (not .Values.erp.persistence.enabled) -}}
{{- fail "reconcileos: erp.persistence.enabled must be true when appEnv is prod" -}}
{{- end -}}
{{- if and .Values.externalDatabase.enabled .Values.bundledPostgres.enabled -}}
{{- fail "reconcileos: externalDatabase.enabled and bundledPostgres.enabled cannot both be true" -}}
{{- end -}}
{{- if and (not .Values.externalDatabase.enabled) (not .Values.bundledPostgres.enabled) -}}
{{- fail "reconcileos: exactly one of externalDatabase.enabled or bundledPostgres.enabled must be true" -}}
{{- end -}}
{{- if eq .Values.llm.provider "azure" -}}
{{- if not (trim (default "" .Values.azure.endpoint)) -}}
{{- fail "reconcileos: azure.endpoint is required when llm.provider is azure" -}}
{{- end -}}
{{- if not (trim (default "" .Values.azure.apiVersion)) -}}
{{- fail "reconcileos: azure.apiVersion is required when llm.provider is azure" -}}
{{- end -}}
{{- end -}}
{{- if and .Values.azure.workloadIdentity.enabled (not (trim (default "" .Values.azure.workloadIdentity.clientId))) -}}
{{- fail "reconcileos: azure.workloadIdentity.clientId is required when workload identity is enabled" -}}
{{- end -}}
{{- if and .Values.langsmith.tracing (not (trim (default "" .Values.secrets.langsmithApiKey))) -}}
{{- fail "reconcileos: secrets.langsmithApiKey is required when langsmith.tracing is true" -}}
{{- end -}}
{{- $cidrRegex := "^((25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\\.){3}(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])/(3[0-2]|[12][0-9]|[1-9])$" -}}
{{- range $cidr := .Values.networkPolicy.externalDatabaseCidrs -}}
{{- if or (not (regexMatch $cidrRegex (toString $cidr))) (regexMatch "/0+$" (toString $cidr)) -}}
{{- fail (printf "reconcileos: networkPolicy.externalDatabaseCidrs entry %q must be an IPv4 CIDR with a /1-/32 prefix (no /0)" $cidr) -}}
{{- end -}}
{{- end -}}
{{- range $cidr := .Values.networkPolicy.azureEgressCidrs -}}
{{- if or (not (regexMatch $cidrRegex (toString $cidr))) (regexMatch "/0+$" (toString $cidr)) -}}
{{- fail (printf "reconcileos: networkPolicy.azureEgressCidrs entry %q must be an IPv4 CIDR with a /1-/32 prefix (no /0)" $cidr) -}}
{{- end -}}
{{- end -}}
{{- if .Values.networkPolicy.enabled -}}
{{- if not .Values.networkPolicy.ingressNamespaceSelector -}}
{{- fail "reconcileos: networkPolicy.ingressNamespaceSelector must not be empty" -}}
{{- end -}}
{{- if not .Values.networkPolicy.dnsNamespaceSelector -}}
{{- fail "reconcileos: networkPolicy.dnsNamespaceSelector must not be empty" -}}
{{- end -}}
{{- if not .Values.networkPolicy.dnsPodSelector -}}
{{- fail "reconcileos: networkPolicy.dnsPodSelector must not be empty" -}}
{{- end -}}
{{- if .Values.externalDatabase.enabled -}}
{{- if not .Values.networkPolicy.externalDatabaseCidrs -}}
{{- fail "reconcileos: networkPolicy.externalDatabaseCidrs must be non-empty when externalDatabase and networkPolicy are enabled" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
