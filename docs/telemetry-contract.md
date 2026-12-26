# Telemetry contract

What each producer has to emit for the dashboards and alerts to work. Names come from the products'
own documentation (links in the last section); series marked **contract** are defined here for services
that do not exist yet.

## Every producer (enforced by the collector)

OTLP resource attributes: `service.name`, `service.version`, `deployment.environment.name`,
`org.profile`, `org.owner`, `org.repo` (plan 2.2). The collector drops spans, logs and metric points
that lack one and counts the drops (`otelcol_processor_filter_*.filtered`; collector self-metric names are version specific, 0.167 has no `_total` suffix; shown on
*Telemetry platform health*, alert `TelemetryContractViolations`). Charts built on `platform-service` get
these through `OTEL_RESOURCE_ATTRIBUTES`. Scraped pods get the same labels from their pod labels
(`org.profile`, `org.owner`, `org.repo`).

Metrics that Prometheus scrapes itself must come from pods annotated `prometheus.io/scrape: "true"`
(plus `prometheus.io/port`, `prometheus.io/path`) or be listed in `platformApps` (LiteLLM and agentgateway are).

## Traces: agent runs (GenAI semantic conventions, still in Development: pin one version)

| Span | Attributes |
|---|---|
| Agent run | name `invoke_agent <agent>`, `gen_ai.operation.name=invoke_agent`, `gen_ai.agent.name` |
| Model call | `gen_ai.operation.name=chat`, `gen_ai.request.model`, `gen_ai.agent.name` |
| Tool call (client side) | `gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`, `gen_ai.agent.name` |

A run is a failed run when its span status is error.

## Traces: agentgateway (service name `agentgateway`)

Server span per MCP request with `mcp.method.name` (`tools/call`), `gen_ai.tool.name`, `mcp.target`,
`jwt.sub` (the caller's SPIFFE ID, absent when unauthenticated), and on a refusal `error.type`
(`Authorization`, `MCP` or `JwtAuth`), `reason` and `http.response.status_code`.

Allowed = a `tools/call` span with no `error.type`. Denied = `error.type` of `Authorization` or `MCP`.
Unauthenticated = `error.type=JwtAuth`, or no `jwt.sub`.

Tempo turns these attributes into span-metric labels (`jwt_sub`, `gen_ai_tool_name`, `error_type`, ...,
see `spanMetricsDimensions` in `charts/tempo/values.yaml`). Add an attribute there before a dashboard uses it.

## Metrics: agentgateway (scraped, port 15020)

`agentgateway_requests_total{status,reason,route}`, `agentgateway_mcp_requests_total{outcome,resource}`
(outcome: `success`, `tool_error`, `protocol_error`, `gateway_error`, `unknown`; both denial kinds land in
`gateway_error`, which is why the allow/deny panels use spans).

## Metrics: LiteLLM (scraped, `/metrics`)

`litellm_proxy_total_requests_metric_total`, `litellm_proxy_failed_requests_metric_total`,
`litellm_spend_metric_total`, `litellm_{input,output,total}_tokens_metric_total`,
`litellm_request_total_latency_metric`, `litellm_llm_api_latency_metric`,
`litellm_llm_api_time_to_first_token_metric`, `litellm_remaining_{api_key,team}_budget_metric`,
`litellm_deployment_state`. Enable with `litellm_settings.callbacks: ["prometheus"]`. From LiteLLM 1.85 the
endpoint needs an API key: set `platformApps[].bearerTokenSecret` on the Prometheus chart.

## Metrics: Hold Desk backend (**contract**, not implemented yet)

| Series | Meaning |
|---|---|
| `holddesk_recommendations_total{stage}` | Recommendations the agent produced |
| `holddesk_pending_approvals` (gauge) | Recommendations waiting for a human |
| `holddesk_database_up` (gauge) | 1 if the database answered at the last scrape, else 0; absent without a database |
| `holddesk_approval_decisions_total{decision}` | `approved`, `rejected`, `expired` |
| `holddesk_approval_wait_seconds` (histogram) | Time from recommendation to decision |
| `holddesk_unapproved_release_attempts_total` | Release calls without an approval. Must stay 0 |
| `holddesk_agent_decisions_total{recommendation,decision}` | A person's decision against the agent's recommendation (`release`, `keep_hold`, `escalate`; `approved`, `rejected`) |
| `holddesk_model_calls_total` | Model calls made for recommendations |
| `holddesk_model_tokens_total{kind}` | Tokens used, `prompt` or `completion` |
| `holddesk_model_cost_usd_total` | Model spend: token counts times the configured price (0 until a price is set) |

## Metrics: delivery exporter (charts/delivery-exporter)

`delivery_pr_open_to_merge_seconds`, `delivery_merge_to_production_seconds`, `delivery_recovery_seconds`
(histograms by `repo`), `delivery_deployments_total{repo,environment,state}` (state `success` or `failure`;
a deployment counts once it has a final status), `control_merged_prs_total`, `control_unreviewed_merges_total`
(merged with no approving review), `control_repos{managed}` (name follows `<profile>-<subject>`),
`delivery_exporter_last_success_timestamp_seconds`. Lead time to production uses the deployed commit's
committer date, which for squash merges is the merge time. Not collected: lines of code, velocity,
anything per person.

## Sources

agentgateway [Prometheus metrics](https://agentgateway.dev/docs/standalone/latest/documentation/observability/metrics/prometheus/),
[MCP request outcomes](https://github.com/agentgateway/website/pull/1447),
[LiteLLM Prometheus metrics](https://docs.litellm.ai/docs/proxy/prometheus),
[agentgateway with SPIRE (span attributes)](https://www.dash0.com/guides/safeguard-mcp-tool-access-agentgateway-spire).
