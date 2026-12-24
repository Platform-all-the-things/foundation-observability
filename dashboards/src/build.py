#!/usr/bin/env python3
"""Generate the Grafana dashboards into charts/grafana/dashboards/*.json.

Engineering: service health (RED), LLM usage and cost, agent runs, telemetry platform health.
Security:    tool grants at the gateway, agent identity (SPIFFE), approvals and policy violations.

Every query names its source series; docs/telemetry-contract.md lists what each producer has to emit.
Run: python3 -I dashboards/src/build.py [outdir]   (default charts/grafana/dashboards)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dash import RATE, Dashboard, dump, steps  # noqa: E402

R = RATE
# --- shared selectors over Tempo's span metrics (see charts/tempo spanMetricsDimensions)
CALLS = "traces_spanmetrics_calls_total"
LAT = "traces_spanmetrics_latency_bucket"
GW = 'service="agentgateway"'
TOOLCALL = f'{GW},mcp_method_name="tools/call"'
DENY = 'error_type=~"Authorization|MCP"'
PASS = 'error_type=""'


def banner(d):
    p = d.stat("Data source", '(sum(increase(traces_spanmetrics_calls_total{synthetic="true"}[15m])) > bool 0) or vector(0)',
               w=4, h=3, desc="Shows SYNTHETIC LOAD while generated data (tools/synthetic) is flowing. Plan D10: the stack is torn down between sessions, so history is generated and must be labelled.",
               thresholds=steps(("green", None), ("orange", 1)), color_mode="background")
    p["fieldConfig"]["defaults"]["mappings"] = [{"type": "value", "options": {
        "0": {"text": "live data", "color": "green"}, "1": {"text": "SYNTHETIC LOAD", "color": "orange"}}}]
    p["options"]["graphMode"] = "none"


def dropped(fn, rng):
    """Collector filter drops across signals. The metric names contain a dot (spans.filtered), so they
    are quoted; each signal is summed on its own because increase()/rate() drop the name."""
    parts = [f'(sum({fn}({{"otelcol_processor_filter_{sig}.filtered"}}[{rng}])) or vector(0))' for sig in ("spans", "logs", "datapoints")]
    return " + ".join(parts)


def ratio_steps(warn, crit):
    return steps(("green", None), ("orange", warn), ("red", crit))


# ---------------------------------------------------------------- engineering
def service_health():
    d = Dashboard("eng-service-health", "Engineering / Service health (RED)",
                  "Request rate, errors and latency per service, from Tempo's span metrics (server spans), plus the service map.",
                  ["engineering", "red"])
    banner(d)
    d.stat("Requests / s", f'sum(rate({CALLS}{{span_kind="SPAN_KIND_SERVER"}}[{R}]))', "reqps", w=5, h=3)
    d.stat("Error ratio", f'sum(rate({CALLS}{{span_kind="SPAN_KIND_SERVER",status_code="STATUS_CODE_ERROR"}}[{R}])) / sum(rate({CALLS}{{span_kind="SPAN_KIND_SERVER"}}[{R}]))',
           "percentunit", w=5, h=3, thresholds=ratio_steps(0.02, 0.05), decimals=1)
    d.stat("p95 latency", f'histogram_quantile(0.95, sum by (le) (rate({LAT}{{span_kind="SPAN_KIND_SERVER"}}[{R}])))', "s", w=5, h=3,
           thresholds=steps(("green", None), ("orange", 2), ("red", 5)))
    d.stat("Services reporting", f'count(count by (service) ({CALLS}{{span_kind="SPAN_KIND_SERVER"}}))', w=5, h=3)
    d.row("Rate, errors, duration")
    d.ts("Request rate by service", f'sum by (service) (rate({CALLS}{{span_kind="SPAN_KIND_SERVER"}}[{R}]))', "reqps", stack=True)
    d.ts("Error ratio by service",
         f'sum by (service) (rate({CALLS}{{span_kind="SPAN_KIND_SERVER",status_code="STATUS_CODE_ERROR"}}[{R}])) / sum by (service) (rate({CALLS}{{span_kind="SPAN_KIND_SERVER"}}[{R}]))',
         "percentunit", min_=0, thresholds=ratio_steps(0.02, 0.05))
    for q, name in ((0.5, "p50"), (0.95, "p95"), (0.99, "p99")):
        d.ts(f"Latency {name} by service", f'histogram_quantile({q}, sum by (le, service) (rate({LAT}{{span_kind="SPAN_KIND_SERVER"}}[{R}])))', "s", w=8, h=7)
    d.row("Service map and slowest operations")
    d.nodegraph("Service map", desc="Built by Tempo's service-graph processor from client and server spans.")
    d.table("Busiest operations (range)", [f'topk(15, sum by (service, span_name) (increase({CALLS}{{span_kind="SPAN_KIND_SERVER"}}[$__range])))'],
            rename={"service": "Service", "span_name": "Operation", "Value": "Calls"})
    d.ts("Service-to-service call rate", 'sum by (client, server) (rate(traces_service_graph_request_total[$__rate_interval]))', "reqps",
         desc="Edges of the service map. Failed edges are the next panel.")
    d.ts("Service-to-service failures", 'sum by (client, server) (rate(traces_service_graph_request_failed_total[$__rate_interval]))', "reqps", thresholds=ratio_steps(0.01, 0.1))
    return d


def llm_usage():
    d = Dashboard("eng-llm-usage", "Engineering / LLM usage and cost (LiteLLM)",
                  "Everything that calls a model goes through LiteLLM (the only model path), so its metrics are the cost and token source of truth.",
                  ["engineering", "llm", "cost"])
    banner(d)
    d.stat("Spend (selected range)", 'sum(increase(litellm_spend_metric_total[$__range]))', "currencyUSD", w=5, h=3, decimals=2)
    d.stat("Tokens (selected range)", 'sum(increase(litellm_total_tokens_metric_total[$__range]))', "short", w=5, h=3)
    d.stat("Requests / s", f'sum(rate(litellm_proxy_total_requests_metric_total[{R}]))', "reqps", w=5, h=3)
    d.stat("Failure ratio", f'sum(rate(litellm_proxy_failed_requests_metric_total[{R}])) / sum(rate(litellm_proxy_total_requests_metric_total[{R}]))',
           "percentunit", w=5, h=3, thresholds=ratio_steps(0.02, 0.05), decimals=1)
    d.row("Cost")
    d.ts("Spend per hour by model", f'sum by (model) (increase(litellm_spend_metric_total[1h]))', "currencyUSD", stack=True,
         desc="increase() over one hour, so the series reads as dollars per hour.")
    d.bars("Spend by team (range)", 'sum by (team) (increase(litellm_spend_metric_total[$__range]))', "{{team}}", "currencyUSD", w=6)
    d.bars("Spend by API key (range)", 'sum by (api_key_alias) (increase(litellm_spend_metric_total[$__range]))', "{{api_key_alias}}", "currencyUSD", w=6)
    d.row("Tokens and traffic")
    d.ts("Tokens per second by direction", [d.q(f'sum(rate(litellm_input_tokens_metric_total[{R}]))', "input"),
                                            d.q(f'sum(rate(litellm_output_tokens_metric_total[{R}]))', "output")], "short", stack=True)
    d.ts("Requests per second by model and status", f'sum by (requested_model, status_code) (rate(litellm_proxy_total_requests_metric_total[{R}]))', "reqps", stack=True)
    d.row("Latency and reliability")
    for q, name in ((0.5, "p50"), (0.95, "p95")):
        d.ts(f"End-to-end latency {name}", f'histogram_quantile({q}, sum by (le, model) (rate(litellm_request_total_latency_metric_bucket[{R}])))', "s", w=6, h=7)
    d.ts("Time to first token p95", f'histogram_quantile(0.95, sum by (le, model) (rate(litellm_llm_api_time_to_first_token_metric_bucket[{R}])))', "s", w=6, h=7)
    d.ts("Failed requests by class", f'sum by (exception_class, exception_status) (rate(litellm_proxy_failed_requests_metric_total[{R}]))', "reqps", w=6, h=7)
    d.row("Budgets and deployments")
    d.table("Remaining budget by API key", ['litellm_remaining_api_key_budget_metric'], w=12, h=7,
            rename={"api_key_alias": "Key", "Value": "Remaining"}, unit_overrides={"Remaining": "currencyUSD"}, sort="Remaining")
    d.table("Deployment state (0 healthy, 1 partial, 2 outage)", ['litellm_deployment_state'], w=12, h=7,
            rename={"litellm_model_name": "Model", "api_provider": "Provider", "Value": "State"})
    return d


def agent_runs():
    runs = f'{CALLS}{{gen_ai_operation_name="invoke_agent"}}'
    d = Dashboard("eng-agent-runs", "Engineering / Agent runs",
                  "Agent runs are traces (GenAI conventions: invoke_agent, chat, execute_tool). Metrics come from Tempo's span metrics, details from the traces and logs.",
                  ["engineering", "agents"])
    banner(d)
    d.stat("Runs (selected range)", f'sum(increase({runs}[$__range]))', "short", w=5, h=3)
    d.stat("Run success ratio", f'1 - sum(increase({runs[:-1]},status_code="STATUS_CODE_ERROR"}}[$__range])) / sum(increase({runs}[$__range]))',
           "percentunit", w=5, h=3, thresholds=steps(("red", None), ("orange", 0.8), ("green", 0.95)), decimals=1)
    d.stat("p95 run duration", f'histogram_quantile(0.95, sum by (le) (rate({LAT}{{gen_ai_operation_name="invoke_agent"}}[{R}])))', "s", w=5, h=3)
    d.stat("Tool calls (selected range)", f'sum(increase({CALLS}{{gen_ai_operation_name="execute_tool"}}[$__range]))', "short", w=5, h=3)
    d.row("Runs")
    d.ts("Runs per minute by agent", f'sum by (gen_ai_agent_name) (rate({runs}[{R}])) * 60', "short", stack=True)
    d.ts("Failed runs per minute by agent", f'sum by (gen_ai_agent_name) (rate({runs[:-1]},status_code="STATUS_CODE_ERROR"}}[{R}])) * 60', "short", stack=True)
    d.ts("Run duration p95 by agent", f'histogram_quantile(0.95, sum by (le, gen_ai_agent_name) (rate({LAT}{{gen_ai_operation_name="invoke_agent"}}[{R}])))', "s")
    d.ts("Model calls per minute by agent", f'sum by (gen_ai_agent_name) (rate({CALLS}{{gen_ai_operation_name="chat"}}[{R}])) * 60', "short")
    d.row("Tools")
    d.ts("Tool calls per minute by tool", f'sum by (gen_ai_tool_name) (rate({CALLS}{{gen_ai_operation_name="execute_tool"}}[{R}])) * 60', "short", stack=True)
    d.ts("Tool call failures per minute by tool",
         f'sum by (gen_ai_tool_name) (rate({CALLS}{{gen_ai_operation_name="execute_tool",status_code="STATUS_CODE_ERROR"}}[{R}])) * 60', "short", stack=True)
    d.row("Traces and logs")
    d.traces("Recent failed agent runs", '{ span.gen_ai.operation.name = "invoke_agent" && status = error }',
             desc="TraceQL against Tempo. Open a row to see the run, its model calls and tool calls.")
    d.logs("Errors in agent logs", '{service_name=~".+"} | detected_level = "error"')
    return d


def delivery():
    prod = 'environment="production"'
    d = Dashboard("eng-delivery", "Engineering / Delivery health (DORA)",
                  "How fast and how safely changes reach production, from pull requests and deployments (charts/delivery-exporter). Repository-level facts only: no lines of code, no velocity, nothing per person.",
                  ["engineering", "delivery", "dora"])
    banner(d)
    d.stat("Production deploys (range)", f'sum(increase(delivery_deployments_total{{{prod},state="success"}}[$__range])) or vector(0)', "short", w=5, h=3)
    d.stat("Change failure rate", f'sum(increase(delivery_deployments_total{{{prod},state="failure"}}[$__range])) / sum(increase(delivery_deployments_total{{{prod}}}[$__range]))',
           "percentunit", w=5, h=3, thresholds=steps(("green", None), ("orange", 0.15), ("red", 0.3)), decimals=1)
    d.stat("Lead time, merge to production (p50)", 'histogram_quantile(0.5, sum by (le) (increase(delivery_merge_to_production_seconds_bucket[$__range])))', "s", w=7, h=3)
    d.stat("Recovery time (p50)", 'histogram_quantile(0.5, sum by (le) (increase(delivery_recovery_seconds_bucket[$__range])))', "s", w=7, h=3)
    d.row("Deployment frequency and stability")
    d.ts("Deployments per day by environment and outcome", 'sum by (environment, state) (increase(delivery_deployments_total[1d]))', "short", stack=True)
    d.ts("Change failure rate by repository", f'sum by (repo) (increase(delivery_deployments_total{{{prod},state="failure"}}[1d])) / sum by (repo) (increase(delivery_deployments_total{{{prod}}}[1d]))',
         "percentunit", min_=0, thresholds=steps(("green", None), ("orange", 0.15), ("red", 0.3)))
    d.row("Lead time and recovery")
    for q, name in ((0.5, "p50"), (0.9, "p90")):
        d.ts(f"Pull request open to merge ({name})", f'histogram_quantile({q}, sum by (le, repo) (increase(delivery_pr_open_to_merge_seconds_bucket[$__range])))', "s", w=6, h=7)
    d.ts("Merge to production (p50 / p90)", [d.q('histogram_quantile(0.5, sum by (le) (increase(delivery_merge_to_production_seconds_bucket[$__range])))', "p50"),
                                            d.q('histogram_quantile(0.9, sum by (le) (increase(delivery_merge_to_production_seconds_bucket[$__range])))', "p90")], "s", w=6, h=7)
    d.ts("Recovery after a failed production deploy (p50 / p90)", [d.q('histogram_quantile(0.5, sum by (le) (increase(delivery_recovery_seconds_bucket[$__range])))', "p50"),
                                                                 d.q('histogram_quantile(0.9, sum by (le) (increase(delivery_recovery_seconds_bucket[$__range])))', "p90")], "s", w=6, h=7)
    d.row("Per repository")
    d.table("Pull requests merged and production deploys (range)", [
        'sum by (repo) (increase(control_merged_prs_total[$__range]))',
        f'sum by (repo) (increase(delivery_deployments_total{{{prod},state="success"}}[$__range]))'], w=24, h=8,
        rename={"repo": "Repository", "Value #A": "PRs merged", "Value #B": "Production deploys"}, sort="PRs merged")
    return d


def platform_health():
    d = Dashboard("eng-telemetry-platform", "Engineering / Telemetry platform health",
                  "Is the observability stack itself healthy and within its budget (7-day retention, about 5 GB in-cluster)?",
                  ["engineering", "platform"])
    banner(d)
    d.stat("Targets down", 'count(up == 0) or vector(0)', "short", w=5, h=3, thresholds=steps(("green", None), ("red", 1)))
    d.stat("Telemetry dropped (contract)", dropped("increase", "$__range"),
           "short", w=5, h=3, thresholds=steps(("green", None), ("orange", 1)),
           desc="Spans, logs and datapoints the collector dropped for missing required resource attributes.")
    d.stat("Prometheus storage", 'prometheus_tsdb_storage_blocks_bytes + prometheus_tsdb_wal_storage_size_bytes', "bytes", w=5, h=3,
           thresholds=steps(("green", None), ("orange", 1.2e9), ("red", 1.5e9)), desc="Retention cap is 1.5 GB (chart value retention.size).")
    d.stat("Active series", 'prometheus_tsdb_head_series', "short", w=5, h=3)
    d.row("Scrape targets")
    d.table("Targets", ['up'], w=12, h=7, rename={"job": "Job", "instance": "Instance", "Value": "Up"}, sort="Up")
    d.ts("Scrape duration by job", 'max by (job) (scrape_duration_seconds)', "s", w=12, h=7)
    d.row("Collector")
    d.ts("Accepted per second", [d.q(f'sum(rate(otelcol_receiver_accepted_spans[{R}]))', "spans"),
                                 d.q(f'sum(rate(otelcol_receiver_accepted_log_records[{R}]))', "logs"),
                                 d.q(f'sum(rate(otelcol_receiver_accepted_metric_points[{R}]))', "metric points")], "short", w=8, h=7)
    d.ts("Refused or failed per second", [d.q(f'sum(rate(otelcol_receiver_refused_spans[{R}]))', "refused spans"),
                                          d.q(f'sum(rate(otelcol_exporter_send_failed_spans[{R}]))', "export failed spans"),
                                          d.q(f'sum(rate(otelcol_exporter_send_failed_log_records[{R}]))', "export failed logs")], "short", w=8, h=7,
         thresholds=steps(("green", None), ("red", 0.01)))
    d.ts("Dropped for missing org attributes per second",
         [d.q(f'sum(rate({{"otelcol_processor_filter_{sig}.filtered"}}[{R}]))', sig) for sig in ("spans", "logs", "datapoints")], "short", w=8, h=7,
         desc="Producers that need onboarding: they send telemetry without service.name, service.version, deployment.environment.name, org.profile, org.owner or org.repo.")
    d.row("Backends")
    d.ts("Tempo spans received / discarded per second", [d.q(f'sum(rate(tempo_distributor_spans_received_total[{R}]))', "received"),
                                                           d.q(f'sum(rate(tempo_discarded_spans_total[{R}]))', "discarded")], "short", w=8, h=7)
    d.ts("Loki lines received / discarded per second", [d.q(f'sum(rate(loki_distributor_lines_received_total[{R}]))', "received"),
                                                          d.q(f'sum(rate(loki_discarded_samples_total[{R}]))', "discarded")], "short", w=8, h=7)
    d.ts("Prometheus samples appended per second", f'rate(prometheus_tsdb_head_samples_appended_total[{R}])', "short", w=8, h=7)
    d.ts("Scrapes rejected by the cardinality limits per second", [d.q(f'sum(rate(prometheus_target_scrapes_exceeded_sample_limit_total[{R}]))', "sample limit"),
                                                                    d.q(f'sum(rate(prometheus_target_scrapes_exceeded_label_limit_total[{R}]))', "label limit")],
         "short", w=12, h=7, thresholds=steps(("green", None), ("red", 0.001)))
    d.ts("Remote-write failures per second", f'sum(rate(prometheus_remote_storage_samples_failed_total[{R}])) or vector(0)', "short", w=12, h=7)
    return d


def slos():
    d = Dashboard("eng-slos", "Engineering / Service level objectives",
                  "Error budget and burn rate for each SLO in slo/specs (7-day period, multi-window burn-rate alerts generated by Sloth).",
                  ["engineering", "slo"])
    banner(d)
    d.stat("SLOs", 'count(slo:objective:ratio)', "short", w=5, h=3)
    d.stat("SLOs over budget", 'count(slo:period_error_budget_remaining:ratio < 0) or vector(0)', "short", w=5, h=3,
           thresholds=steps(("green", None), ("red", 1)))
    d.stat("Fastest burn (1h)", 'max(slo:sli_error:ratio_rate1h / on (sloth_id) group_left () (1 - slo:objective:ratio))', "none", w=5, h=3,
           thresholds=steps(("green", None), ("orange", 2), ("red", 8)), desc="Budget burn rate over the last hour: 1 uses the budget exactly over the 7-day period.")
    d.row("Error budget")
    d.table("Objectives", ['slo:objective:ratio', 'slo:period_error_budget_remaining:ratio', 'slo:period_burn_rate:ratio'], w=24, h=7,
            rename={"sloth_id": "SLO", "Value #A": "Objective", "Value #B": "Budget left", "Value #C": "Burn rate (period)"},
            unit_overrides={"Objective": "percentunit", "Budget left": "percentunit"}, sort="Budget left")
    d.ts("Error budget remaining", 'slo:period_error_budget_remaining:ratio', "percentunit", w=12, h=8)
    d.ts("Current burn rate (5m)", 'slo:current_burn_rate:ratio', "none", w=12, h=8, thresholds=steps(("green", None), ("orange", 2), ("red", 8)))
    d.row("Alerts")
    d.table("Firing SLO alerts", ['ALERTS{alertstate="firing",sloth_id!=""}'], w=24, h=6,
            rename={"alertname": "Alert", "sloth_id": "SLO", "severity": "Severity", "Value": "Firing"})
    return d


# ---------------------------------------------------------------- security
def tool_grants():
    d = Dashboard("sec-tool-grants", "Security / Tool grants (agentgateway)",
                  "What the gateway allowed and denied. Every agent tool call passes through agentgateway, which enforces ToolGrants. Denials are spans with error.type Authorization or MCP.",
                  ["security", "gateway"])
    banner(d)
    d.stat("Allowed (range)", f'sum(increase({CALLS}{{{TOOLCALL},{PASS}}}[$__range])) or vector(0)', "short", w=5, h=3)
    d.stat("Denied (range)", f'sum(increase({CALLS}{{{TOOLCALL},{DENY}}}[$__range])) or vector(0)', "short", w=5, h=3,
           thresholds=steps(("green", None), ("orange", 1)))
    d.stat("Deny ratio", f'(sum(increase({CALLS}{{{TOOLCALL},{DENY}}}[$__range])) or vector(0)) / sum(increase({CALLS}{{{TOOLCALL}}}[$__range]))',
           "percentunit", w=5, h=3, thresholds=ratio_steps(0.1, 0.25), decimals=1)
    d.stat("Gateway targets up", 'sum(up{job="agentgateway"}) or vector(0)', "short", w=5, h=3, thresholds=steps(("red", None), ("green", 1)))
    d.row("Allow and deny over time")
    d.ts("Tool calls per minute: allowed vs denied", [d.q(f'sum(rate({CALLS}{{{TOOLCALL},{PASS}}}[{R}])) * 60', "allowed"),
                                                       d.q(f'sum(rate({CALLS}{{{TOOLCALL},{DENY}}}[{R}])) * 60', "denied")], "short", stack=True)
    d.ts("MCP requests by outcome", f'sum by (outcome) (rate(agentgateway_mcp_requests_total[{R}]))', "reqps", stack=True,
         desc="Gateway's own counter. Both denials and gateway faults count as gateway_error; the span-based panels separate them by error.type.")
    d.row("By tool")
    d.table("Denied calls by tool (range)", [f'sum by (gen_ai_tool_name, error_type) (increase({CALLS}{{{TOOLCALL},{DENY}}}[$__range]))'], w=12, h=8,
            rename={"gen_ai_tool_name": "Tool", "error_type": "Reason", "Value": "Denied"}, sort="Denied",
            desc="A tool that is denied again and again is either a missing grant or an agent trying something it was never given.")
    d.bars("Allowed calls by tool (range)", f'sum by (gen_ai_tool_name) (increase({CALLS}{{{TOOLCALL},{PASS}}}[$__range]))', "{{gen_ai_tool_name}}", w=12)
    d.row("By caller")
    d.table("Allow and deny by caller identity (range)", [
        f'sum by (jwt_sub) (increase({CALLS}{{{TOOLCALL},{PASS}}}[$__range]))',
        f'sum by (jwt_sub) (increase({CALLS}{{{TOOLCALL},{DENY}}}[$__range]))'], w=24, h=8,
        rename={"jwt_sub": "Caller (SPIFFE ID)", "Value #A": "Allowed", "Value #B": "Denied"}, sort="Denied")
    d.row("Gateway HTTP")
    d.ts("Requests by status and reason", f'sum by (status, reason) (rate(agentgateway_requests_total[{R}]))', "reqps", w=12, stack=True)
    d.traces("Recent denied calls", '{ resource.service.name = "agentgateway" && span.error.type = "Authorization" }', w=12)
    return d


def agent_identity():
    d = Dashboard("sec-agent-identity", "Security / Agent identity (SPIFFE)",
                  "Who is calling. Each agent has a SPIFFE identity that the gateway verifies and that travels in traces and audit. Calls without a valid identity, or from an unexpected trust domain, are the signal here.",
                  ["security", "identity", "spiffe"])
    banner(d)
    d.var_text("trust_domain", "Expected trust domain", "example.org")
    d.stat("Identified callers", f'count(count by (jwt_sub) (increase({CALLS}{{{GW},jwt_sub!=""}}[$__range]))) or vector(0)', "short", w=5, h=3)
    d.stat("Identity coverage", f'sum(increase({CALLS}{{{TOOLCALL},jwt_sub!=""}}[$__range])) / sum(increase({CALLS}{{{TOOLCALL}}}[$__range]))',
           "percentunit", w=5, h=3, thresholds=steps(("red", None), ("orange", 0.95), ("green", 0.999)), decimals=1,
           desc="Share of gateway tool calls that carried a verified identity. Anything below 100% is a gap.")
    d.stat("Failed JWT checks (range)", f'sum(increase({CALLS}{{{GW},error_type="JwtAuth"}}[$__range])) or vector(0)', "short", w=5, h=3,
           thresholds=steps(("green", None), ("orange", 1)))
    d.stat("Foreign trust domain calls (range)", f'sum(increase({CALLS}{{{TOOLCALL},jwt_sub!="",jwt_sub!~"spiffe://$trust_domain/.*"}}[$__range])) or vector(0)',
           "short", w=5, h=3, thresholds=steps(("green", None), ("red", 1)))
    d.row("Callers")
    d.ts("Calls per minute by caller", f'sum by (jwt_sub) (rate({CALLS}{{{TOOLCALL},jwt_sub!=""}}[{R}])) * 60', "short", stack=True)
    d.ts("Calls without a verified identity per minute", [d.q(f'sum(rate({CALLS}{{{TOOLCALL},jwt_sub=""}}[{R}])) * 60', "no identity"),
                                                            d.q(f'sum(rate({CALLS}{{{GW},error_type="JwtAuth"}}[{R}])) * 60', "JWT rejected")],
         "short", thresholds=steps(("green", None), ("red", 0.01)))
    d.row("Detail")
    d.table("Callers (range)", [f'sum by (jwt_sub) (increase({CALLS}{{{TOOLCALL},jwt_sub!=""}}[$__range]))',
                                f'sum by (jwt_sub) (increase({CALLS}{{{TOOLCALL},jwt_sub!="",{DENY}}}[$__range]))'], w=24, h=8,
            rename={"jwt_sub": "SPIFFE ID", "Value #A": "Calls", "Value #B": "Denied"}, sort="Calls")
    d.traces("Recent calls without identity", '{ resource.service.name = "agentgateway" && span.error.type = "JwtAuth" }', w=24, h=7)
    return d


def control_health():
    d = Dashboard("sec-control-health", "Security / Control health",
                  "Are the organisation's controls holding: repositories under the naming grammar, every merge reviewed, the exporter that watches them alive.",
                  ["security", "controls", "governance"])
    banner(d)
    d.stat("Repositories outside the grammar", 'sum(control_repos{managed="false"}) or vector(0)', "short", w=6, h=3, thresholds=steps(("green", None), ("orange", 1)),
           desc="Repositories whose name is not <profile>-<subject> (plan section 4). They have no profile, so no ruleset binds them.")
    d.stat("Merges without an approving review (range)", 'sum(increase(control_unreviewed_merges_total[$__range])) or vector(0)', "short", w=6, h=3, thresholds=steps(("green", None), ("red", 1)))
    d.stat("Share of merges reviewed (range)", '1 - (sum(increase(control_unreviewed_merges_total[$__range])) or vector(0)) / sum(increase(control_merged_prs_total[$__range]))',
           "percentunit", w=6, h=3, thresholds=steps(("red", None), ("orange", 0.95), ("green", 1)), decimals=1)
    d.stat("Exporter last success", 'time() - max(delivery_exporter_last_success_timestamp_seconds)', "s", w=6, h=3, thresholds=steps(("green", None), ("orange", 900), ("red", 1800)))
    d.row("Reviews")
    d.ts("Merges without an approving review per day", 'sum by (repo) (increase(control_unreviewed_merges_total[1d]))', "short", stack=True, w=12, h=8)
    d.table("Merged and unreviewed by repository (range)", [
        'sum by (repo) (increase(control_merged_prs_total[$__range]))',
        'sum by (repo) (increase(control_unreviewed_merges_total[$__range]))'], w=12, h=8,
        rename={"repo": "Repository", "Value #A": "Merged", "Value #B": "Without approval"}, sort="Without approval")
    d.row("Repositories")
    d.ts("Repositories by grammar", 'sum by (managed) (control_repos)', "short", w=12, h=7)
    d.ts("Failed production deploys per day", 'sum by (repo) (increase(delivery_deployments_total{environment="production",state="failure"}[1d]))', "short", stack=True, w=12, h=7)
    return d


def approvals_policy():
    d = Dashboard("sec-approvals-policy", "Security / Approvals and policy violations",
                  "Human approval of what the agent recommends (the agent never releases a hold alone), and everything that breaks a policy: denied tools, budgets, rate limits, telemetry contract violations.",
                  ["security", "approvals", "policy"])
    banner(d)
    d.stat("Pending approvals", 'sum(holddesk_pending_approvals)', "short", w=5, h=3, thresholds=steps(("green", None), ("orange", 10), ("red", 20)),
           desc="Hold Desk telemetry contract (docs/telemetry-contract.md). No data until the backend emits it.")
    d.stat("Releases without approval (range)", 'sum(increase(holddesk_unapproved_release_attempts_total[$__range])) or vector(0)', "short", w=5, h=3,
           thresholds=steps(("green", None), ("red", 1)), desc="Must be zero: an agent must never release a hold on its own.")
    d.stat("Approval rate (range)", 'sum(increase(holddesk_approval_decisions_total{decision="approved"}[$__range])) / sum(increase(holddesk_approval_decisions_total[$__range]))',
           "percentunit", w=5, h=3, decimals=0)
    d.stat("Firing alerts", 'count(ALERTS{alertstate="firing"}) or vector(0)', "short", w=5, h=3, thresholds=steps(("green", None), ("red", 1)))
    d.row("Approvals")
    d.ts("Approval decisions per hour", 'sum by (decision) (increase(holddesk_approval_decisions_total[1h]))', "short", stack=True)
    d.ts("Time to decision p50 / p95", [d.q(f'histogram_quantile(0.5, sum by (le) (rate(holddesk_approval_wait_seconds_bucket[{R}])))', "p50"),
                                        d.q(f'histogram_quantile(0.95, sum by (le) (rate(holddesk_approval_wait_seconds_bucket[{R}])))', "p95")], "s")
    d.ts("Recommendations per hour by stage", 'sum by (stage) (increase(holddesk_recommendations_total[1h]))', "short", w=12, h=7)
    d.ts("Pending approvals", 'sum(holddesk_pending_approvals)', "short", w=12, h=7)
    d.row("Policy violations")
    d.ts("Denied tool calls per minute", f'sum by (error_type) (rate({CALLS}{{{TOOLCALL},{DENY}}}[{R}])) * 60', "short", stack=True, w=8, h=7)
    d.ts("Model gateway auth and limit errors per minute", f'sum by (exception_status) (rate(litellm_proxy_failed_requests_metric_total{{exception_status=~"401|403|429"}}[{R}])) * 60',
         "short", stack=True, w=8, h=7, desc="401/403: bad or missing key. 429: rate limit or budget reached.")
    d.ts("Telemetry contract violations per minute", f'({dropped("rate", R)}) * 60', "short", w=8, h=7)
    d.row("Budgets and alerts")
    d.table("API keys at or below budget", ['litellm_remaining_api_key_budget_metric <= 1'], w=8, h=8,
            rename={"api_key_alias": "Key", "Value": "Remaining"}, unit_overrides={"Remaining": "currencyUSD"})
    d.table("Firing alerts", ['ALERTS{alertstate="firing"}'], w=16, h=8,
            rename={"alertname": "Alert", "severity": "Severity", "category": "Category", "Value": "Firing"})
    return d


def hold_desk_value():
    d = Dashboard("eng-hold-desk-value", "Hold Desk / Value: time to clear, agreement, cost",
                  "The three numbers that show whether Hold Desk is worth running: how long a hold takes from recommendation to decision, how often people agree with the agent, and what each recommendation costs in model spend.",
                  ["engineering", "hold-desk", "value"])
    banner(d)
    agreed = ('(sum(increase(holddesk_agent_decisions_total{recommendation="release",decision="approved"}[$__range])) '
              '+ sum(increase(holddesk_agent_decisions_total{recommendation="keep_hold",decision="rejected"}[$__range])))')
    decided = 'sum(increase(holddesk_agent_decisions_total{recommendation=~"release|keep_hold"}[$__range]))'
    d.stat("Median time to clear a hold", 'histogram_quantile(0.5, sum by (le) (increase(holddesk_approval_wait_seconds_bucket[$__range])))', "s", w=6, h=4,
           desc="From the recommendation to the person's decision. Bucket resolution, so read it as a range, not an exact figure.")
    d.stat("Agreement with the agent", f'{agreed} / {decided}', "percentunit", w=6, h=4, decimals=0,
           desc="Approved when the agent said release, rejected when it said keep_hold. Escalations are left out (the agent made no call).")
    d.stat("Model cost per recommendation", 'sum(increase(holddesk_model_cost_usd_total[$__range])) / sum(increase(holddesk_model_calls_total[$__range]))', "currencyUSD", w=6, h=4, decimals=4,
           desc="Token counts from the model gateway times the price set in LLM_PRICE_IN_PER_MTOK and LLM_PRICE_OUT_PER_MTOK. Shows 0 until a price is configured.")
    d.stat("Decisions in range", 'sum(increase(holddesk_approval_decisions_total[$__range]))', "short", w=6, h=4)
    d.row("Time to clear")
    d.ts("Time to decision p50 / p95", [d.q(f'histogram_quantile(0.5, sum by (le) (rate(holddesk_approval_wait_seconds_bucket[{R}])))', "p50"),
                                        d.q(f'histogram_quantile(0.95, sum by (le) (rate(holddesk_approval_wait_seconds_bucket[{R}])))', "p95")], "s", w=12, h=7)
    d.ts("Holds waiting for a person", 'sum(holddesk_pending_approvals)', "short", w=12, h=7)
    d.row("Agreement")
    d.ts("Decisions by the agent's recommendation", 'sum by (recommendation, decision) (increase(holddesk_agent_decisions_total[1h]))', "short", stack=True, w=12, h=7)
    d.ts("Agreement over time", '(sum(increase(holddesk_agent_decisions_total{recommendation="release",decision="approved"}[6h])) + sum(increase(holddesk_agent_decisions_total{recommendation="keep_hold",decision="rejected"}[6h]))) / sum(increase(holddesk_agent_decisions_total{recommendation=~"release|keep_hold"}[6h]))',
         "percentunit", w=12, h=7, min_=0)
    d.row("Cost")
    d.ts("Model spend per hour", 'sum(increase(holddesk_model_cost_usd_total[1h]))', "currencyUSD", w=12, h=7)
    d.ts("Tokens per hour", 'sum by (kind) (increase(holddesk_model_tokens_total[1h]))', "short", stack=True, w=12, h=7)
    return d


ALL = [service_health, llm_usage, agent_runs, delivery, slos, platform_health, tool_grants, agent_identity, approvals_policy, control_health, hold_desk_value]


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "..", "charts", "grafana", "dashboards")
    os.makedirs(out, exist_ok=True)
    keep = set()
    for fn in ALL:
        d = fn()
        name = d.uid + ".json"
        keep.add(name)
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            fh.write(dump(d))
    for f in os.listdir(out):
        if f.endswith(".json") and f not in keep:
            os.remove(os.path.join(out, f))
    print(f"wrote {len(keep)} dashboards to {os.path.normpath(out)}")


if __name__ == "__main__":
    main()
