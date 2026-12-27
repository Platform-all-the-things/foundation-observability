# Telemetry Platform Alert Runbooks

## ScrapeTargetDown

- **Severity / Category:** `warning` / `engineering`
- **Signal:** Prometheus `up == 0` for a scrape target for 5 minutes.
- **Triage:**
  1. Check the pod status and readiness probe for `{{ $labels.job }}` (`{{ $labels.instance }}`).
  2. Inspect Prometheus `/targets` for connection refused, DNS, or TLS errors.
- **Remediation:** Restore the target pod or fix the scrape port/path annotation in its Helm values.

## CollectorExportFailing

- **Severity / Category:** `critical` / `engineering`
- **Signal:** `otel-collector` failed to export spans or logs for 5 minutes.
- **Triage:**
  1. Inspect `otel-collector` logs for exporter errors targeting Tempo (`:4317`) or Loki (`:3100`).
  2. Check Tempo and Loki pod readiness and disk headroom.
- **Remediation:** Restore the downstream telemetry backend and verify `otelcol_exporter_send_failed_*` returns to zero.

## CollectorRefusingData

- **Severity / Category:** `warning` / `engineering`
- **Signal:** `otel-collector` memory limiter or queue is refusing spans or logs for 5 minutes.
- **Triage:**
  1. Check `otel-collector` memory usage against its container limit.
  2. Identify noisy producers via the Telemetry platform health dashboard.
- **Remediation:** Throttle noisy debug logging at the producer or increase collector memory limits and batch sizing.

## TelemetryContractViolations

- **Severity / Category:** `warning` / `security`
- **Signal:** `otel-collector` filter processor is dropping telemetry missing required org resource attributes for 10 minutes.
- **Triage:**
  1. Open the Telemetry platform health dashboard and review dropped signal counts.
  2. Audit recent workload deployments for missing `service.name`, `service.version`, `deployment.environment.name`, `org.profile`, `org.owner`, or `org.repo`.
- **Remediation:** Update the offending workload's OTel resource attributes per `docs/telemetry-contract.md` and redeploy via PR.

## PrometheusCardinalityLimitHit

- **Severity / Category:** `warning` / `engineering`
- **Signal:** Scrapes of a job exceeded `sampleLimit` or `labelLimit` in the last 15 minutes.
- **Triage:**
  1. Inspect the target's `/metrics` endpoint for unbounded label values (such as request IDs or user IDs).
  2. Review `limits.sampleLimit` and `limits.labelLimit` in `charts/prometheus/values.yaml`.
- **Remediation:** Remove high-cardinality labels from the emitting service before raising scrape limits.

## PrometheusStorageNearCap

- **Severity / Category:** `warning` / `engineering`
- **Signal:** Prometheus TSDB blocks plus WAL exceed 1.3 GB of the 1.5 GB cap for 15 minutes.
- **Triage:**
  1. Check TSDB head series count and top cardinality metrics in Prometheus status UI.
  2. Verify whether retention sizing matches the environment's traffic volume.
- **Remediation:** Drop unnecessary high-cardinality series or adjust `retention.size` and `dataVolumeSizeLimit` via PR.

## HoldDeskDatabaseDown

- **Severity / Category:** `critical` / `engineering`
- **Signal:** `holddesk_database_up` is 0 on any backend replica for 2 minutes.
- **What still holds:** the pod stays up, approvals are refused and nothing is released.
- **Triage:**
  1. Check the database pod or managed instance, and its recent events.
  2. Look for `postgres pool error` in the backend logs; check network policies between the backend and the database.
- **Remediation:** Restore the database. The backend reconnects by itself; approvals work again without a restart.
