#!/usr/bin/env python3
"""Verify Hold Desk backend OTel traces (Tempo) and holddesk_* metrics (Prometheus)
against docs/telemetry-contract.md.

Can be used both as a CLI against live Tempo/Prometheus/Collector endpoints in kind
and imported by unit tests.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from typing import Any

REQUIRED_RESOURCE_ATTRS = (
    "service.name",
    "service.version",
    "deployment.environment.name",
    "org.profile",
    "org.owner",
    "org.repo",
)

REQUIRED_TOOLS = (
    "get_hold",
    "get_customer_credit",
    "get_order",
)


def _attr_value(val: dict[str, Any]) -> Any:
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in val:
            return val[key]
    return None


def _attrs_to_dict(attrs: list[dict[str, Any]] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in attrs or []:
        k = item.get("key")
        v = _attr_value(item.get("value") or {})
        if k is not None and v is not None:
            out[k] = v
    return out


def validate_trace(
    trace_payload: dict[str, Any],
    *,
    expected_service: str = "hold-desk-backend",
    expected_agent: str = "hold-desk-credit",
    required_tools: tuple[str, ...] = REQUIRED_TOOLS,
) -> list[str]:
    """Return a list of contract violation strings (empty means valid)."""
    errors: list[str] = []
    batches = trace_payload.get("batches") or trace_payload.get("resourceSpans") or []
    if not batches:
        return ["trace payload contains no resourceSpans/batches"]

    found_invoke = False
    found_tools: set[str] = set()
    matched_service_batches = 0

    for batch in batches:
        res_attrs = _attrs_to_dict((batch.get("resource") or {}).get("attributes"))
        if res_attrs.get("service.name") != expected_service:
            continue
        matched_service_batches += 1

        for req_attr in REQUIRED_RESOURCE_ATTRS:
            val = res_attrs.get(req_attr)
            if val is None or str(val).strip() == "":
                errors.append(f"missing required resource attribute: {req_attr}")

        scope_spans = batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []
        for ss in scope_spans:
            for span in ss.get("spans") or []:
                s_attrs = _attrs_to_dict(span.get("attributes"))
                op = s_attrs.get("gen_ai.operation.name")
                if (
                    span.get("name") == f"invoke_agent {expected_agent}"
                    and op == "invoke_agent"
                    and s_attrs.get("gen_ai.agent.name") == expected_agent
                ):
                    found_invoke = True
                if op == "execute_tool" and s_attrs.get("gen_ai.agent.name") == expected_agent:
                    tool = s_attrs.get("gen_ai.tool.name")
                    if isinstance(tool, str):
                        found_tools.add(tool)

    if matched_service_batches == 0:
        errors.append(f"no resourceSpans found for service.name={expected_service}")
        return errors

    if not found_invoke:
        errors.append(f"missing invoke_agent span for agent {expected_agent}")

    for tool in required_tools:
        if tool not in found_tools:
            errors.append(f"missing execute_tool span for tool {tool}")

    return errors


def validate_holddesk_metrics(samples: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Validate Prometheus instant-query results for Hold Desk metrics.

    samples maps metric name -> Prometheus `data.result` list.
    """
    errors: list[str] = []

    rec = samples.get("holddesk_recommendations_total") or []
    credit_rec = [
        float(r["value"][1])
        for r in rec
        if (r.get("metric") or {}).get("stage") == "credit"
    ]
    if not credit_rec or max(credit_rec) < 1.0:
        errors.append("holddesk_recommendations_total{stage='credit'} must be >= 1")

    dec = samples.get("holddesk_approval_decisions_total") or []
    approved_dec = [
        float(r["value"][1])
        for r in dec
        if (r.get("metric") or {}).get("decision") == "approved"
    ]
    if not approved_dec or max(approved_dec) < 1.0:
        errors.append("holddesk_approval_decisions_total{decision='approved'} must be >= 1")

    pending = samples.get("holddesk_pending_approvals") or []
    if not pending:
        errors.append("holddesk_pending_approvals series is missing")

    wait_count = samples.get("holddesk_approval_wait_seconds_count") or []
    if not wait_count or max(float(r["value"][1]) for r in wait_count) < 1.0:
        errors.append("holddesk_approval_wait_seconds_count must be >= 1")

    unapproved = samples.get("holddesk_unapproved_release_attempts_total") or []
    if not unapproved:
        errors.append("holddesk_unapproved_release_attempts_total series is missing")
    elif any(float(r["value"][1]) != 0.0 for r in unapproved):
        errors.append("holddesk_unapproved_release_attempts_total must stay 0")

    return errors


def parse_filter_drops(metrics_text: str) -> float:
    """Sum all otelcol_processor_filter_*_filtered* span drop counters from collector /metrics."""
    total = 0.0
    pattern = re.compile(
        r'^otelcol_processor_filter_spans[a-zA-Z0-9_]*\{[^}]*\}\s+([0-9eE.+\-]+)$'
    )
    pattern_no_labels = re.compile(
        r'^otelcol_processor_filter_spans[a-zA-Z0-9_]*\s+([0-9eE.+\-]+)$'
    )
    for line in metrics_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = pattern.match(line) or pattern_no_labels.match(line)
        if m:
            total += float(m.group(1))
    return total


def _http_get_json(url: str, timeout: int = 10) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get_text(url: str, timeout: int = 10) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Hold Desk OTel traces and Prometheus metrics")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_trace = sub.add_parser("check-trace", help="Assert valid trace exists in Tempo for service")
    p_trace.add_argument("--tempo", required=True, help="Tempo base URL, e.g. http://127.0.0.1:13200")
    p_trace.add_argument("--service", default="hold-desk-backend")
    p_trace.add_argument("--agent", default="hold-desk-credit")

    p_metrics = sub.add_parser("check-metrics", help="Assert holddesk_* metrics exist in Prometheus")
    p_metrics.add_argument("--prometheus", required=True, help="Prometheus base URL, e.g. http://127.0.0.1:19090")

    p_drops = sub.add_parser("collector-drops", help="Print current collector filter span drop count")
    p_drops.add_argument("--collector-metrics", required=True, help="Collector metrics URL, e.g. http://127.0.0.1:18888/metrics")

    args = parser.parse_args()

    if args.cmd == "check-trace":
        base = args.tempo.rstrip("/")
        q = urllib.parse.urlencode({"tags": f"service.name={args.service}", "limit": "10"})
        search = _http_get_json(f"{base}/api/search?{q}")
        traces = search.get("traces") or []
        if not traces:
            print(f"FAIL: no traces found in Tempo for service.name={args.service}", file=sys.stderr)
            return 1
        last_errors: list[str] = []
        for t in traces:
            tid = t.get("traceID")
            if not tid:
                continue
            payload = _http_get_json(f"{base}/api/traces/{tid}")
            errs = validate_trace(payload, expected_service=args.service, expected_agent=args.agent)
            if not errs:
                print(f"ok   trace {tid} for {args.service} satisfied telemetry contract")
                return 0
            last_errors = errs
        print(f"FAIL: traces found for {args.service}, but none satisfied contract: {last_errors}", file=sys.stderr)
        return 1

    if args.cmd == "check-metrics":
        base = args.prometheus.rstrip("/")
        metric_names = (
            "holddesk_recommendations_total",
            "holddesk_approval_decisions_total",
            "holddesk_pending_approvals",
            "holddesk_approval_wait_seconds_count",
            "holddesk_unapproved_release_attempts_total",
        )
        samples: dict[str, list[dict[str, Any]]] = {}
        for name in metric_names:
            q = urllib.parse.urlencode({"query": name})
            resp = _http_get_json(f"{base}/api/v1/query?{q}")
            if resp.get("status") != "success":
                print(f"FAIL: Prometheus query failed for {name}: {resp}", file=sys.stderr)
                return 1
            samples[name] = (resp.get("data") or {}).get("result") or []
        errs = validate_holddesk_metrics(samples)
        if errs:
            print(f"FAIL: Hold Desk metrics contract violations: {errs}", file=sys.stderr)
            return 1
        print("ok   all holddesk_* Prometheus metrics satisfied telemetry contract")
        return 0

    if args.cmd == "collector-drops":
        text = _http_get_text(args.collector_metrics)
        print(int(parse_filter_drops(text)))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
