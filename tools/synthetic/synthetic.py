#!/usr/bin/env python3
"""Synthetic telemetry for the dashboards (plan D10: the stack is torn down between sessions,
so dashboard history comes from generated data, and it is labelled as such).

Two outputs, both plain standard library:
  * OTLP/HTTP JSON pushed to the collector: agent runs as traces (agent -> LLM call -> MCP tool
    call through the gateway -> mock ERP), the gateway allowing and denying tool grants with a
    SPIFFE identity, logs that carry trace ids, and one producer that omits the required
    resource attributes (the collector must drop it).
  * A Prometheus /metrics page imitating the series LiteLLM, agentgateway and the Hold Desk
    backend expose (names from their docs; see docs/telemetry-contract.md).

Every series carries synthetic="true" or the resource attribute synthetic=true. Nothing here
is real traffic.

  synthetic.py --collector http://localhost:4318 --metrics-port 9100 --duration 900
"""
import argparse
import json
import os
import random
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

TRUST_DOMAIN = "example.org"
AGENTS = {
    "hold-desk-credit": {"sa": "hold-desk-credit-agent", "tools": ["erp_get_order", "erp_get_customer_credit", "erp_list_holds"]},
    "hold-desk-pricing": {"sa": "hold-desk-pricing-agent", "tools": ["erp_get_order", "erp_get_price_list"]},
}
UNGRANTED = ["erp_release_hold", "erp_update_credit_limit"]
MODELS = ["claude-sonnet-5-5", "claude-haiku-5-5"]
REQUIRED = {"service.version": "0.1.0", "deployment.environment.name": "local", "org.profile": "release",
            "org.owner": "platform-apps", "org.repo": "release-hold-desk-backend"}


def attrs(d):
    out = []
    for k, v in d.items():
        if isinstance(v, bool):
            out.append({"key": k, "value": {"boolValue": v}})
        elif isinstance(v, int):
            out.append({"key": k, "value": {"intValue": str(v)}})
        else:
            out.append({"key": k, "value": {"stringValue": str(v)}})
    return out


def resource(service, with_required=True, extra=None):
    r = {"service.name": service, "synthetic": "true"}
    if with_required:
        r.update(REQUIRED)
        r["org.repo"] = service if service.startswith(("release-", "foundation-")) else REQUIRED["org.repo"]
    r.update(extra or {})
    return {"attributes": attrs(r)}


def span(trace, sid, parent, name, kind, start, dur, a=None, error=None):
    s = {"traceId": trace, "spanId": sid, "name": name, "kind": kind,
         "startTimeUnixNano": str(int(start * 1e9)), "endTimeUnixNano": str(int((start + dur) * 1e9)),
         "attributes": attrs(a or {})}
    if parent:
        s["parentSpanId"] = parent
    if error:
        s["status"] = {"code": 2, "message": error}
    return s


def rid(n):
    return os.urandom(n).hex()


def post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- synthetic data tool; the base URL is passed on the command line
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as exc:  # the stack may be starting
        print("push failed:", path, exc)


class State:
    """Counters behind /metrics."""
    def __init__(self):
        self.lock = threading.Lock()
        self.c = {}
        self.g = {"holddesk_pending_approvals": 0, "holddesk_database_up": 1}
        self.h = {}

    def inc(self, name, labels, v=1.0):
        with self.lock:
            self.c[(name, tuple(sorted(labels.items())))] = self.c.get((name, tuple(sorted(labels.items()))), 0.0) + v

    def observe(self, name, labels, v, buckets):
        with self.lock:
            key = (name, tuple(sorted(labels.items())))
            h = self.h.setdefault(key, {"b": [0] * len(buckets), "sum": 0.0, "n": 0, "bk": buckets})
            for i, b in enumerate(buckets):
                if v <= b:
                    h["b"][i] += 1
            h["sum"] += v
            h["n"] += 1

    def render(self):
        def lab(t, extra=None):
            items = list(t) + list((extra or {}).items())
            return "{" + ",".join(f'{k}="{v}"' for k, v in items) + "}"
        lines = []
        with self.lock:
            for (n, t), v in sorted(self.c.items()):
                lines.append(f"{n}{lab(t)} {v}")
            for (n, t), h in sorted(self.h.items()):
                for b, c in zip(h["bk"], h["b"]):
                    lines.append(f'{n}_bucket{lab(t, {"le": b})} {c}')
                lines.append(f'{n}_bucket{lab(t, {"le": "+Inf"})} {h["n"]}')
                lines.append(f"{n}_sum{lab(t)} {h['sum']}")
                lines.append(f"{n}_count{lab(t)} {h['n']}")
            for n, v in self.g.items():
                lines.append(f'{n}{{synthetic="true"}} {v}')
            for team, v in (("credit", 42.0), ("pricing", 3.5)):
                lines.append(f'litellm_remaining_team_budget_metric{{team="{team}",team_alias="{team}",synthetic="true"}} {v}')
            for key, v in (("hold-desk-credit", 18.0), ("hold-desk-pricing", 0.0)):
                lines.append(f'litellm_remaining_api_key_budget_metric{{hashed_api_key="h-{key}",api_key_alias="{key}",synthetic="true"}} {v}')
            lines.append('control_repos{managed="true",synthetic="true"} 5')
            lines.append('control_repos{managed="false",synthetic="true"} 2')
            lines.append(f'delivery_exporter_last_success_timestamp_seconds{{synthetic="true"}} {int(time.time())}')
            for m in MODELS:
                lines.append(f'litellm_deployment_state{{litellm_model_name="{m}",model_id="{m}",api_base="https://api.example.invalid",api_provider="anthropic",synthetic="true"}} 0')
        return "\n".join(lines) + "\n"


STATE = State()
LAT = [0.25, 0.5, 1, 2, 4, 8, 16]


def metrics_server(port):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = STATE.render().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    HTTPServer(("0.0.0.0", port), H).serve_forever()


def one_agent_run(base, rng):
    name = rng.choice(list(AGENTS))
    ag = AGENTS[name]
    spiffe = f"spiffe://{TRUST_DOMAIN}/ns/release-hold-desk/sa/{ag['sa']}"
    now = time.time() - 4.0
    trace = rid(16)
    model = rng.choice(MODELS)
    denied = rng.random() < 0.12
    unauth = rng.random() < 0.03
    llm_fail = rng.random() < 0.04
    tool = rng.choice(UNGRANTED) if denied else rng.choice(ag["tools"])
    root, llm, call, gw_srv, erp = rid(8), rid(8), rid(8), rid(8), rid(8)
    run_err = "tool call denied by policy" if denied else ("llm upstream error" if llm_fail else None)
    agent_spans = [
        span(trace, root, None, f"invoke_agent {name}", 1, now, 3.4,
             {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": name}, run_err),
        span(trace, llm, root, f"chat {model}", 3, now + 0.1, 1.2,
             {"gen_ai.operation.name": "chat", "gen_ai.request.model": model, "gen_ai.agent.name": name},
             "429 rate limited" if llm_fail else None),
        span(trace, call, root, f"execute_tool {tool}", 3, now + 1.5, 1.0,
             {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool, "gen_ai.agent.name": name},
             "denied" if denied or unauth else None),
    ]
    gw_attrs = {"mcp.method.name": "tools/call", "gen_ai.tool.name": tool, "mcp.target": "erp-mock",
                "jwt.sub": "" if unauth else spiffe}
    gw_err = None
    if unauth:
        gw_attrs.pop("jwt.sub")
        gw_attrs.update({"error.type": "JwtAuth", "reason": "Authorization", "http.response.status_code": 401})
        gw_err = "JWT validation failed"
    elif denied:
        gw_attrs.update({"error.type": "Authorization", "reason": "Authorization", "http.response.status_code": 400})
        gw_err = "authorization failed: tool not granted"
    gw_spans = [span(trace, gw_srv, call, "tools/call " + tool, 2, now + 1.55, 0.9, gw_attrs, gw_err)]
    erp_spans = [] if (denied or unauth) else [span(trace, erp, gw_srv, f"GET /{tool}", 2, now + 1.7, 0.4, {"http.request.method": "GET"})]
    def rs(service, spans):
        return {"resource": resource(service), "scopeSpans": [{"scope": {"name": "synthetic"}, "spans": spans}]}
    resource_spans = [rs("kagent-hold-desk", agent_spans), rs("agentgateway", gw_spans)]
    if erp_spans:
        resource_spans.append(rs("release-erp-mock", erp_spans))
    post(base, "/v1/traces", {"resourceSpans": resource_spans})
    post(base, "/v1/logs", {"resourceLogs": [{"resource": resource("kagent-hold-desk"), "scopeLogs": [{"logRecords": [
        {"timeUnixNano": str(int(time.time() * 1e9)), "severityText": "ERROR" if run_err else "INFO",
         "severityNumber": 17 if run_err else 9, "body": {"stringValue": f"agent run {name}: {run_err or 'recommendation produced'}"},
         "traceId": trace, "spanId": root, "attributes": attrs({"gen_ai.agent.name": name})}]}]}]})

    # Prometheus-side series
    key = f"{name}"
    status = "429" if llm_fail else "200"
    lbl = {"requested_model": model, "model": model, "team": ag["sa"].split("-")[2], "team_alias": ag["sa"].split("-")[2],
           "api_key_alias": key, "hashed_api_key": f"h-{key}", "api_provider": "anthropic", "synthetic": "true"}
    STATE.inc("litellm_proxy_total_requests_metric_total", {**lbl, "status_code": status})
    if llm_fail:
        STATE.inc("litellm_proxy_failed_requests_metric_total", {**lbl, "exception_status": "429", "exception_class": "RateLimitError"})
    else:
        tin, tout = rng.randint(800, 4000), rng.randint(100, 900)
        STATE.inc("litellm_input_tokens_metric_total", lbl, tin)
        STATE.inc("litellm_output_tokens_metric_total", lbl, tout)
        STATE.inc("litellm_total_tokens_metric_total", lbl, tin + tout)
        rate = (3.0, 15.0) if "sonnet" in model else (1.0, 5.0)
        STATE.inc("litellm_spend_metric_total", lbl, (tin * rate[0] + tout * rate[1]) / 1e6)
        lat = rng.uniform(0.6, 5.0)
        hl = {k: lbl[k] for k in ("model", "team", "api_key_alias", "requested_model", "api_provider", "synthetic")}
        STATE.observe("litellm_request_total_latency_metric", hl, lat, LAT)
        STATE.observe("litellm_llm_api_latency_metric", hl, lat * 0.9, LAT)
        STATE.observe("litellm_llm_api_time_to_first_token_metric", hl, lat * 0.3, LAT)
    outcome = "gateway_error" if (denied or unauth) else ("tool_error" if rng.random() < 0.03 else "success")
    STATE.inc("agentgateway_mcp_requests_total", {"outcome": outcome, "resource": tool, "synthetic": "true"})
    STATE.inc("agentgateway_requests_total", {"status": "401" if unauth else ("400" if denied else "200"),
                                                "reason": "Authorization" if (denied or unauth) else "", "route": "mcp", "synthetic": "true"})
    # Hold Desk contract
    STATE.inc("holddesk_recommendations_total", {"stage": "credit" if "credit" in name else "pricing", "synthetic": "true"})
    ptok, ctok = rng.randint(800, 2500), rng.randint(100, 500)
    STATE.inc("holddesk_model_calls_total", {"synthetic": "true"})
    STATE.inc("holddesk_model_tokens_total", {"kind": "prompt", "synthetic": "true"}, ptok)
    STATE.inc("holddesk_model_tokens_total", {"kind": "completion", "synthetic": "true"}, ctok)
    STATE.inc("holddesk_model_cost_usd_total", {"synthetic": "true"}, (ptok * 0.6 + ctok * 2.5) / 1e6)
    if rng.random() < 0.6 and not run_err:
        STATE.g["holddesk_pending_approvals"] = min(25, STATE.g["holddesk_pending_approvals"] + 1)
    elif STATE.g["holddesk_pending_approvals"] > 0:
        STATE.g["holddesk_pending_approvals"] -= 1
        decision = rng.choice(["approved", "approved", "rejected", "expired"])
        STATE.inc("holddesk_approval_decisions_total", {"decision": decision, "synthetic": "true"})
        if decision != "expired":
            rec = rng.choice(["release", "release", "keep_hold", "escalate"])
            STATE.inc("holddesk_agent_decisions_total", {"recommendation": rec, "decision": decision, "synthetic": "true"})
        STATE.observe("holddesk_approval_wait_seconds", {"synthetic": "true"}, rng.uniform(20, 1800), [30, 60, 300, 900, 1800, 3600])


DB = [60, 300, 900, 3600, 4 * 3600, 86400, 3 * 86400, 7 * 86400, 14 * 86400]
REPOS = ["release-hold-desk-backend", "release-hold-desk-mcp", "release-erp-mock", "foundation-cluster", "foundation-observability"]


def delivery_tick(rng):
    """Series the delivery exporter (charts/delivery-exporter) emits, with generated values."""
    repo = rng.choice(REPOS)
    syn = {"synthetic": "true"}
    STATE.inc("control_merged_prs_total", {"repo": repo, **syn})
    if rng.random() < 0.04:
        STATE.inc("control_unreviewed_merges_total", {"repo": repo, **syn})
    STATE.observe("delivery_pr_open_to_merge_seconds", {"repo": repo, **syn}, rng.expovariate(1 / 5400), DB)
    for env in ("staging", "production"):
        if rng.random() < 0.7:
            state = "failure" if rng.random() < (0.08 if env == "production" else 0.05) else "success"
            STATE.inc("delivery_deployments_total", {"repo": repo, "environment": env, "state": state, **syn})
            if env == "production" and state == "success":
                STATE.observe("delivery_merge_to_production_seconds", {"repo": repo, **syn}, rng.expovariate(1 / 7200), DB)
            if env == "production" and state == "failure":
                STATE.observe("delivery_recovery_seconds", {"repo": repo, **syn}, rng.expovariate(1 / 3000), DB)


def rogue_push(base):
    """A producer without the required org attributes: the collector must drop this."""
    now = time.time()
    r = {"attributes": attrs({"service.name": "unlabelled-experiment", "synthetic": "true"})}
    post(base, "/v1/traces", {"resourceSpans": [{"resource": r, "scopeSpans": [{"spans": [
        span(rid(16), rid(8), None, "rogue", 2, now - 1, 0.1)]}]}]})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--collector", default="http://localhost:4318")
    ap.add_argument("--metrics-port", type=int, default=9100)
    ap.add_argument("--duration", type=int, default=0, help="seconds; 0 = until interrupted")
    ap.add_argument("--rate", type=float, default=2.0, help="agent runs per second")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    threading.Thread(target=metrics_server, args=(a.metrics_port,), daemon=True).start()
    end = time.time() + a.duration if a.duration else float("inf")
    n = 0
    while time.time() < end:
        one_agent_run(a.collector, rng)
        n += 1
        if n % 10 == 0:
            rogue_push(a.collector)
        if n % 4 == 0:
            delivery_tick(rng)
        time.sleep(1.0 / a.rate)


if __name__ == "__main__":
    main()
