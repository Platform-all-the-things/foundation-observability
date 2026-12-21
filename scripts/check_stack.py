#!/usr/bin/env python3
"""Check a running stack (scripts/e2e-docker.sh up): the pipelines carried data, Grafana loaded every
dashboard, and every Prometheus query in every dashboard parses and runs. Empty results are
listed; they are expected only for series a producer has not emitted yet (see EXPECTED_EMPTY).
Plain standard library. Run with python3 -I."""
import argparse
import glob
import json
import re
import sys
import urllib.parse
import urllib.request

# Series from producers that do not exist yet (docs/telemetry-contract.md) or need a failure to appear.
EXPECTED_EMPTY = ("ALERTS", "slo:", "delivery_deployments_total{environment=\"production\",state=\"failure\"", "otelcol_processor_filter_datapoints", "otelcol_processor_filter_logs", "datapoints.filtered", "otelcol_receiver_accepted_metric_points",
                  "prometheus_target_scrapes_exceeded", "prometheus_remote_storage_samples_failed",
                  "otelcol_exporter_send_failed", "otelcol_receiver_refused", "tempo_discarded_spans_total",
                  "loki_discarded_samples_total", "holddesk_unapproved_release_attempts_total",
                  "litellm_remaining_api_key_budget_metric <= 1")


def get(url):
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- check script; the URL is the local stack address passed on the command line
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def prom_query(base, expr):
    q = urllib.parse.urlencode({"query": expr})
    return get(f"{base}/api/v1/query?{q}")


def subst(expr):
    return (expr.replace("$__rate_interval", "1m").replace("$__range", "10m").replace("$trust_domain", "example.org"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prometheus", required=True)
    ap.add_argument("--grafana", required=True)
    ap.add_argument("--dashboards", required=True)
    a = ap.parse_args()
    bad = 0

    for what, expr in (("collector accepted spans", "sum(otelcol_receiver_accepted_spans) > 0"),
                       ("collector accepted logs", "sum(otelcol_receiver_accepted_log_records) > 0"),
                       ("span metrics generated", "sum(traces_spanmetrics_calls_total) > 0"),
                       ("service graph generated", "sum(traces_service_graph_request_total) > 0"),
                       ("loki received lines", "sum(loki_distributor_lines_received_total) > 0"),
                       ("collector dropped telemetry without org attributes", 'sum({__name__=~"otelcol_processor_filter_spans.filtered"}) > 0'),
                       ("all scrape targets up", "min(up) == 1")):
        res = prom_query(a.prometheus, expr)["data"]["result"]
        print(("ok   " if res else "FAIL ") + what)
        bad += 0 if res else 1

    health = get(a.grafana + "/api/health")
    print("ok   grafana database " + health.get("database", "?"))
    ds = get(a.grafana + "/api/datasources")
    names = sorted(d["uid"] for d in ds)
    print(("ok   " if names == ["loki", "prometheus", "tempo"] else "FAIL ") + "datasources " + ",".join(names))
    bad += names != ["loki", "prometheus", "tempo"]
    for d in ds:
        h = get(f"{a.grafana}/api/datasources/uid/{d['uid']}/health")
        ok = h.get("status") == "OK"
        print(("ok   " if ok else "FAIL ") + f"datasource health {d['uid']}: {h.get('message', '')[:70]}")
        bad += not ok

    files = sorted(glob.glob(a.dashboards + "/*.json"))
    found = {x["uid"] for x in get(a.grafana + "/api/search?type=dash-db")}
    for f in files:
        dash = json.load(open(f))
        loaded = dash["uid"] in found
        print(("ok   " if loaded else "FAIL ") + f"dashboard loaded in grafana: {dash['uid']}")
        bad += not loaded
        for p in dash["panels"]:
            for t in p.get("targets", []):
                ds = (t.get("datasource") or p.get("datasource") or {}).get("uid")
                if t.get("queryType") == "serviceMap":
                    continue  # evaluated in the browser by the Tempo plugin, not through /api/ds/query
                if ds in ("tempo", "loki"):
                    # Traces, logs and the service map go through Grafana's own query API.
                    body = json.dumps({"queries": [dict(t, intervalMs=15000, maxDataPoints=500)], "from": "now-30m", "to": "now"}).encode()
                    req = urllib.request.Request(a.grafana + "/api/ds/query", data=body, headers={"Content-Type": "application/json"})
                    try:
                        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- check script; the URL is the local stack address passed on the command line
                        res = json.load(urllib.request.urlopen(req, timeout=60))["results"]["A"]
                        err = res.get("error")
                    except Exception as exc:
                        err = str(exc)
                    print(("FAIL " if err else "ok   ") + f"{ds} query: {dash['uid']} / {p['title']}" + (f": {err}" if err else ""))
                    bad += bool(err)
                    continue
                if ds != "prometheus" or "expr" not in t:
                    continue
                expr = subst(t["expr"])
                try:
                    r = prom_query(a.prometheus, expr)
                except Exception as exc:
                    print(f"FAIL {dash['uid']} / {p['title']}: {exc}\n     {expr}")
                    bad += 1
                    continue
                if r["status"] != "success":
                    print(f"FAIL {dash['uid']} / {p['title']}: {r.get('error')}\n     {expr}")
                    bad += 1
                elif not r["data"]["result"]:
                    expected = any(k in t["expr"] for k in EXPECTED_EMPTY)
                    print(("note " if expected else "WARN ") + f"empty: {dash['uid']} / {p['title']}  [{t['expr'][:90]}]")
                    bad += 0 if expected else 1
    print("check-stack: " + ("ok" if not bad else f"{bad} problem(s)"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
