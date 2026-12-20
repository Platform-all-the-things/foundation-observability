# foundation-observability

Telemetry pipelines, dashboards, alerts and the checks around them, kept as code. Owned by
`platform-foundation` (profile `foundation`, two approvals and code-owner review).

The stack follows plan decision D1 and the sizing in D10: OpenTelemetry Collector, then Prometheus
(metrics), Tempo (traces, with span metrics and the service graph) and Loki (logs), read through
Grafana. Seven days of retention, about 5 GB of in-cluster storage in total, full trace sampling,
no managed monitoring service.

## Contents

| Path | Purpose |
|---|---|
| `charts/otel-collector` | OTLP gateway. Drops telemetry that lacks the required `org.*` resource attributes (and counts the drops), then fans out to Prometheus, Tempo and Loki. |
| `charts/prometheus` | 7-day, size-capped Prometheus. Remote-write receiver, Kubernetes discovery by annotation, LiteLLM and agentgateway scrape jobs, alert and recording rules from `charts/prometheus/rules/`. |
| `charts/tempo` | Tempo 3 in single-binary mode. Generates span metrics (tool, identity and agent dimensions) and the service graph into Prometheus. |
| `charts/loki` | Loki in single-binary mode with OTLP log ingestion. |
| `charts/grafana` | Grafana with provisioned data sources (metrics to traces to logs links) and the dashboards in `charts/grafana/dashboards/`. |
| `charts/delivery-exporter` | Delivery (DORA) and control-health metrics from the GitHub API: PR lead time, deployments, change failure, recovery, repositories outside the naming grammar, merges without an approving review. Pull model, one read-only token, runs the script in `files/exporter.py` on a pinned Python image. |
| `charts/platform-service` | Vendored copy of the org's library chart from `foundation-cluster` (v0.1.0). Replace with a published dependency once the chart is on GHCR. |
| `dashboards/src` | Dashboards as code: a small Python builder. `python3 -I dashboards/src/build.py` regenerates the JSON; CI fails when the committed JSON is stale. |
| `slo/specs`, `slo/windows` | SLOs as Sloth specs (7-day period, multi-window burn-rate alerts). `scripts/build-slos.sh` compiles them to `charts/prometheus/rules/slo-*.yaml`; CI fails when those are stale. |
| `tools/synthetic` | Generated telemetry (agent runs, gateway allows and denies with SPIFFE identities, LiteLLM and Hold Desk series). Labelled `synthetic`, and the dashboards show a SYNTHETIC LOAD banner while it flows. |
| `tests/rules`, `tests/exporter` | `promtool` unit tests for the alert rules; unit tests for the exporter (`python3 -I -m unittest discover -s tests/exporter`). |
| `docs/telemetry-contract.md` | What every producer must emit for the dashboards to light up. |
| `adapters/{local,gke,aks,eks}` | Cloud adapter values, copied from `foundation-cluster`. |

## Dashboards

Engineering: **Service health (RED)**, **LLM usage and cost (LiteLLM)**, **Agent runs**, **Delivery health (DORA)**, **Service level objectives**, **Telemetry platform health**.
Security: **Tool grants (agentgateway)**, **Agent identity (SPIFFE)**, **Approvals and policy violations**, **Control health**.

Each one answers a question in its description; see `docs/telemetry-contract.md` for the series behind it.
Rework rate and the bypass-event count from the plan are not covered yet: rework needs a definition, and the audit log that records bypasses is an Enterprise API.

## Install

Every chart installs with an adapter file and an environment file, like every chart in the organisation:

```bash
helm dependency build charts/prometheus
helm upgrade --install prometheus charts/prometheus -n foundation-observability \
  -f adapters/local/values.yaml -f charts/prometheus/values-local.yaml
# same for loki, tempo, otel-collector, grafana (order does not matter; pods retry until the others are up)
```

Releases are named after their chart (`prometheus`, `tempo`, ...) because the charts reach each other by
those service names. Staging and production Grafana need an existing Secret (`grafana-admin`, key
`admin-password`); the chart refuses to render without one. Local installs serve dashboards to anonymous
viewers (ClusterIP only).

## Checks

| Check | Command | Needs |
|---|---|---|
| Governance render matrix (lint, render, schema, policy; 4 clouds x 3 environments) + guard checks | `GOVERNANCE_DIR=../governance-org scripts/render-matrix.sh` | helm, kubeconform, PyYAML |
| Each product's own validator on the rendered config (`promtool`, `otelcol validate`, `tempo -config.verify`, `loki -verify-config`) | `scripts/config-check.sh` | docker |
| Alert rule syntax and unit tests | `scripts/rules-check.sh` | docker |
| End to end: pinned images with the rendered config, synthetic data through the collector, every dashboard query executed | `scripts/e2e-docker.sh up && scripts/e2e-docker.sh check; scripts/e2e-docker.sh down` | docker, helm |

All images are pinned by digest and published for amd64 and arm64. Nothing here publishes to GHCR.
