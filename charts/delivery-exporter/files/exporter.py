#!/usr/bin/env python3
"""Delivery and control-health metrics for the organisation, from the GitHub API (plan 2.2).

Pull model: no inbound webhook endpoint, one read-only token. Every POLL_SECONDS it looks at
recent pull requests and deployments of the organisation's repositories and serves Prometheus
metrics on :9101/metrics.

Delivery (DORA):
  delivery_pr_open_to_merge_seconds              histogram, PR opened -> merged
  delivery_merge_to_production_seconds           histogram, merge commit -> successful production deployment
  delivery_deployments_total{repo,environment,state}   deployment outcomes (change failure rate = failure / all)
  delivery_recovery_seconds                      histogram, failed production deployment -> next success
Control health:
  control_repos{managed}                         repositories whose name follows <profile>-<subject>
  control_unreviewed_merges_total{repo}          merged PRs with no approving review
  control_merged_prs_total{repo}
Exporter health:
  delivery_exporter_last_success_timestamp_seconds, delivery_exporter_errors_total

Not tracked, on purpose: lines of code, velocity, per-person counts. Only repository-level facts.
State is in memory (seen ids); after a restart the lookback window is read again, so counters
restart from the window, not from zero history. Standard library only.
"""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

PROFILES = ("release", "foundation", "tooling", "governance", "sandbox")
NAME = re.compile(r"^(%s)-[a-z0-9]+(-[a-z0-9]+)*$" % "|".join(PROFILES))
BUCKETS = [60, 300, 900, 3600, 4 * 3600, 86400, 3 * 86400, 7 * 86400, 14 * 86400]


def ts(s):
    """GitHub timestamp (2026-12-19T10:00:00Z) -> epoch seconds."""
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


class GitHub:
    def __init__(self, token="", api="https://api.github.com"):
        self.token, self.api = token, api

    def get(self, path, **params):
        url = self.api + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                                   "User-Agent": "platform-delivery-exporter",
                                                   **({"Authorization": "Bearer " + self.token} if self.token else {})})
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- the API base is the operator's config (default https://api.github.com), not request input
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.counters, self.gauges, self.hists = {}, {}, {}

    def inc(self, name, labels=None, v=1):
        k = (name, tuple(sorted((labels or {}).items())))
        with self.lock:
            self.counters[k] = self.counters.get(k, 0) + v

    def set(self, name, labels, v):
        with self.lock:
            self.gauges[(name, tuple(sorted(labels.items())))] = v

    def observe(self, name, v, labels=None):
        k = (name, tuple(sorted((labels or {}).items())))
        with self.lock:
            h = self.hists.setdefault(k, {"b": [0] * len(BUCKETS), "sum": 0.0, "n": 0})
            for i, b in enumerate(BUCKETS):
                if v <= b:
                    h["b"][i] += 1
            h["sum"] += v
            h["n"] += 1

    def render(self):
        def lab(t, extra=()):
            items = list(t) + list(extra)
            return "{" + ",".join('%s="%s"' % (k, v) for k, v in items) + "}" if items else ""
        out = []
        with self.lock:
            for (n, t), v in sorted(self.counters.items()):
                out.append("%s%s %s" % (n, lab(t), v))
            for (n, t), v in sorted(self.gauges.items()):
                out.append("%s%s %s" % (n, lab(t), v))
            for (n, t), h in sorted(self.hists.items()):
                for b, c in zip(BUCKETS, h["b"]):
                    out.append("%s_bucket%s %s" % (n, lab(t, [("le", b)]), c))
                out.append("%s_bucket%s %s" % (n, lab(t, [("le", "+Inf")]), h["n"]))
                out.append("%s_sum%s %s" % (n, lab(t), h["sum"]))
                out.append("%s_count%s %s" % (n, lab(t), h["n"]))
        return "\n".join(out) + "\n"


class Collector:
    def __init__(self, gh, org, metrics, lookback_days=14, now=time.time):
        self.gh, self.org, self.m, self.lookback, self.now = gh, org, metrics, lookback_days * 86400, now
        self.seen_prs, self.seen_deployments = set(), set()
        self.failed_since = {}   # repo -> epoch of first unrecovered production failure

    def repos(self):
        repos, page = [], 1
        while True:
            batch = self.gh.get("/orgs/%s/repos" % self.org, per_page=100, page=page, type="all")
            repos += [r for r in batch if not r.get("archived")]
            if len(batch) < 100:
                return repos
            page += 1

    def poll(self):
        repos = self.repos()
        managed = [r for r in repos if NAME.match(r["name"])]
        self.m.set("control_repos", {"managed": "true"}, len(managed))
        self.m.set("control_repos", {"managed": "false"}, len(repos) - len(managed))
        for r in managed:
            self.pull_requests(r["name"])
            self.deployments(r["name"])

    def pull_requests(self, repo):
        cutoff = self.now() - self.lookback
        prs = self.gh.get("/repos/%s/%s/pulls" % (self.org, repo), state="closed", sort="updated", direction="desc", per_page=30)
        for pr in prs:
            if not pr.get("merged_at") or ts(pr["merged_at"]) < cutoff or pr["id"] in self.seen_prs:
                continue
            self.seen_prs.add(pr["id"])
            self.m.observe("delivery_pr_open_to_merge_seconds", max(0, ts(pr["merged_at"]) - ts(pr["created_at"])), {"repo": repo})
            self.m.inc("control_merged_prs_total", {"repo": repo})
            reviews = self.gh.get("/repos/%s/%s/pulls/%d/reviews" % (self.org, repo, pr["number"]), per_page=100)
            if not any(rv.get("state") == "APPROVED" for rv in reviews):
                self.m.inc("control_unreviewed_merges_total", {"repo": repo})

    def deployments(self, repo):
        cutoff = self.now() - self.lookback
        deps = self.gh.get("/repos/%s/%s/deployments" % (self.org, repo), per_page=30)
        for dep in sorted(deps, key=lambda d: d["created_at"]):
            if dep["id"] in self.seen_deployments or ts(dep["created_at"]) < cutoff:
                continue
            statuses = self.gh.get("/repos/%s/%s/deployments/%d/statuses" % (self.org, repo, dep["id"]), per_page=10)
            final = next((s for s in statuses if s["state"] in ("success", "failure", "error")), None)
            if not final:
                continue  # still in progress: look again next poll
            self.seen_deployments.add(dep["id"])
            env, state = dep["environment"], ("failure" if final["state"] in ("failure", "error") else "success")
            self.m.inc("delivery_deployments_total", {"repo": repo, "environment": env, "state": state})
            if env != "production":
                continue
            done = ts(final["created_at"])
            if state == "failure":
                self.failed_since.setdefault(repo, done)
                continue
            if repo in self.failed_since:
                self.m.observe("delivery_recovery_seconds", max(0, done - self.failed_since.pop(repo)), {"repo": repo})
            commit = self.gh.get("/repos/%s/%s/commits/%s" % (self.org, repo, dep["sha"]))
            self.m.observe("delivery_merge_to_production_seconds", max(0, done - ts(commit["commit"]["committer"]["date"])), {"repo": repo})


def serve(metrics, port):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = metrics.render().encode() if self.path.startswith("/metrics") else b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    HTTPServer(("0.0.0.0", port), H).serve_forever()


def main():
    org = os.environ["GITHUB_ORG"]
    metrics = Metrics()
    col = Collector(GitHub(os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_API", "https://api.github.com")), org, metrics,
                    int(os.environ.get("LOOKBACK_DAYS", "14")))
    threading.Thread(target=serve, args=(metrics, int(os.environ.get("PORT", "9101"))), daemon=True).start()
    every = int(os.environ.get("POLL_SECONDS", "300"))
    while True:
        try:
            col.poll()
            metrics.set("delivery_exporter_last_success_timestamp_seconds", {}, int(time.time()))
        except Exception as exc:  # keep serving; the staleness alert fires if this persists
            metrics.inc("delivery_exporter_errors_total")
            print("poll failed:", exc, flush=True)
        time.sleep(every)


if __name__ == "__main__":
    main()
