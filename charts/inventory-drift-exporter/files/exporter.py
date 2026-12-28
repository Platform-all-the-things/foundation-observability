#!/usr/bin/env python3
"""Live inventory and drift exporter (capability 4.4 / S5.1).

Compares observed live platform state against a declared baseline across six
governance-relevant inventory domains:
  - agents
  - skills
  - tool_grants
  - secrets (metadata only; secret values are stripped and never exported)
  - network_policies
  - prompt_hashes (verified via SHA-256 against mounted prompt files or observed snapshot)

Exposes:
  GET /healthz    -> 200 ok
  GET /metrics    -> Prometheus 0.0.4 text format
  GET /inventory  -> JSON live inventory and drift summary

CLI one-shot gate mode:
  exporter.py --once --expected expected.json --observed observed.json [--prompts-dir dir] [--check-drift]
  Exits 0 when clean, 1 when drift is detected (with --check-drift), 2 on load/schema errors.

Standard library only.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

KINDS = (
    "agents",
    "skills",
    "tool_grants",
    "secrets",
    "network_policies",
    "prompt_hashes",
)

DRIFT_REASONS = ("prompt_hash_mismatch", "missing", "unexpected", "changed")
FORBIDDEN_SECRET_KEYS = frozenset({"data", "stringData", "string_data", "value", "values", "plaintext"})
SHA256_RE = re.compile(r"^(?:sha256:)?([0-9a-fA-F]{64})$")


def normalize_sha256(value):
    if not isinstance(value, str):
        return None
    m = SHA256_RE.match(value.strip())
    if not m:
        return None
    return "sha256:" + m.group(1).lower()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def _sanitize_entry(kind, entry):
    """Normalize an inventory entry and strip any accidental secret values."""
    if not isinstance(entry, dict):
        return {"value": entry}
    cleaned = {}
    for k, v in sorted(entry.items()):
        if kind == "secrets" and k in FORBIDDEN_SECRET_KEYS:
            continue
        if isinstance(v, list):
            if all(isinstance(x, (str, int, float, bool)) for x in v):
                cleaned[k] = sorted(v)
            else:
                cleaned[k] = v
        elif isinstance(v, dict):
            cleaned[k] = _sanitize_entry(kind, v)
        else:
            cleaned[k] = v
    if kind == "prompt_hashes" and "sha256" in cleaned:
        norm = normalize_sha256(cleaned["sha256"])
        if norm:
            cleaned["sha256"] = norm
    return cleaned


def canonical_digest(obj):
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def load_snapshot(path):
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: snapshot root must be a JSON object")
    out = {}
    for kind in KINDS:
        section = doc.get(kind, {})
        if not isinstance(section, dict):
            raise ValueError(f"{path}: section {kind!r} must be a JSON object")
        out[kind] = {str(name): _sanitize_entry(kind, entry) for name, entry in section.items()}
    return out


def resolve_live_prompts(expected, observed, prompts_dir):
    """Compute live SHA-256 digests from prompt files in prompts_dir when configured."""
    if not prompts_dir or not os.path.isdir(prompts_dir):
        return observed
    prompts_root = os.path.realpath(prompts_dir)
    resolved = {k: dict(v) for k, v in observed.items()}
    obs_prompts = dict(resolved.get("prompt_hashes", {}))
    expected_prompts = expected.get("prompt_hashes", {})

    seen_files = set()
    for skill, exp_meta in expected_prompts.items():
        rel_path = str(exp_meta.get("path") or f"{skill}.md")
        full_path = os.path.realpath(os.path.join(prompts_root, rel_path))
        if os.path.commonpath([prompts_root, full_path]) != prompts_root:
            raise ValueError(f"prompt path escapes prompts_dir: {rel_path!r}")
        seen_files.add(os.path.relpath(full_path, prompts_root))
        if os.path.isfile(full_path):
            obs_prompts[skill] = {
                "path": rel_path,
                "sha256": sha256_file(full_path),
            }
        else:
            # Expected prompt file missing on disk -> drop from observed so drift reports missing.
            obs_prompts.pop(skill, None)

    # Detect unexpected prompt files on disk that are not declared in baseline.
    for fname in sorted(os.listdir(prompts_root)):
        if fname.startswith("."):
            continue
        full_path = os.path.realpath(os.path.join(prompts_root, fname))
        if os.path.commonpath([prompts_root, full_path]) != prompts_root or not os.path.isfile(full_path):
            continue
        if os.path.relpath(full_path, prompts_root) not in seen_files:
            skill_name = os.path.splitext(fname)[0]
            if skill_name not in obs_prompts:
                obs_prompts[skill_name] = {
                    "path": fname,
                    "sha256": sha256_file(full_path),
                }

    resolved["prompt_hashes"] = obs_prompts
    return resolved


def compare_inventory(expected, observed):
    """Compare expected baseline vs observed live inventory across all six domains."""
    drifts = []
    counts = {}
    drift_counts = {kind: {reason: 0 for reason in DRIFT_REASONS} for kind in KINDS}
    prompt_hash_matches = {}
    item_digests = []

    for kind in KINDS:
        exp_items = expected.get(kind, {})
        obs_items = observed.get(kind, {})
        counts[kind] = {"expected": len(exp_items), "observed": len(obs_items)}

        for name in sorted(exp_items):
            exp_val = _sanitize_entry(kind, exp_items[name])
            if name not in obs_items:
                drift_counts[kind]["missing"] += 1
                drifts.append({
                    "kind": kind,
                    "name": name,
                    "reason": "missing",
                    "expected_digest": canonical_digest(exp_val),
                })
                if kind == "prompt_hashes":
                    prompt_hash_matches[name] = 0
                continue

            obs_val = _sanitize_entry(kind, obs_items[name])
            obs_dig = canonical_digest(obs_val)
            item_digests.append((kind, name, obs_dig))

            if kind == "prompt_hashes":
                exp_hash = normalize_sha256(exp_val.get("sha256"))
                obs_hash = normalize_sha256(obs_val.get("sha256"))
                if not exp_hash or not obs_hash or exp_hash != obs_hash:
                    drift_counts[kind]["prompt_hash_mismatch"] += 1
                    prompt_hash_matches[name] = 0
                    drifts.append({
                        "kind": "prompt_hashes",
                        "name": name,
                        "reason": "prompt_hash_mismatch",
                        "expected_sha256": exp_hash or str(exp_val.get("sha256", "")),
                        "observed_sha256": obs_hash or str(obs_val.get("sha256", "")),
                    })
                else:
                    prompt_hash_matches[name] = 1
            else:
                exp_dig = canonical_digest(exp_val)
                if exp_dig != obs_dig:
                    drift_counts[kind]["changed"] += 1
                    drifts.append({
                        "kind": kind,
                        "name": name,
                        "reason": "changed",
                        "expected_digest": exp_dig,
                        "observed_digest": obs_dig,
                    })

        for name in sorted(obs_items):
            if name not in exp_items:
                obs_val = _sanitize_entry(kind, obs_items[name])
                obs_dig = canonical_digest(obs_val)
                item_digests.append((kind, name, obs_dig))
                drift_counts[kind]["unexpected"] += 1
                drifts.append({
                    "kind": kind,
                    "name": name,
                    "reason": "unexpected",
                    "observed_digest": obs_dig,
                })
                if kind == "prompt_hashes":
                    prompt_hash_matches[name] = 0

    return {
        "status": "drifted" if drifts else "clean",
        "drift_detected": 1 if drifts else 0,
        "total_drifts": len(drifts),
        "counts": counts,
        "drift_counts": drift_counts,
        "prompt_hash_matches": prompt_hash_matches,
        "item_digests": item_digests,
        "drifts": drifts,
    }


def _escape_label(val):
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.gauges = {}
        self.counters = {}
        self.latest_report = {
            "status": "unknown",
            "drift_detected": 0,
            "total_drifts": 0,
            "counts": {},
            "drifts": [],
            "prompt_hash_matches": {},
            "last_success_timestamp": 0,
        }

    def inc(self, name, labels=None, v=1):
        k = (name, tuple(sorted((labels or {}).items())))
        with self.lock:
            self.counters[k] = self.counters.get(k, 0) + v

    def apply_report(self, report, now_ts):
        new_gauges = {}
        for kind, pair in report["counts"].items():
            new_gauges[("inventory_items", (("kind", kind), ("source", "expected")))] = pair["expected"]
            new_gauges[("inventory_items", (("kind", kind), ("source", "observed")))] = pair["observed"]
        for kind, name, dig in report["item_digests"]:
            short_dig = dig.replace("sha256:", "")[:16]
            new_gauges[("inventory_item_info", (("digest", short_dig), ("kind", kind), ("name", name)))] = 1
        for kind, reasons in report["drift_counts"].items():
            kind_total = 0
            for reason, cnt in reasons.items():
                new_gauges[("inventory_drift_items", (("kind", kind), ("reason", reason)))] = cnt
                kind_total += cnt
            new_gauges[("inventory_drift_total", (("kind", kind),))] = kind_total
        for skill, matched in report["prompt_hash_matches"].items():
            new_gauges[("inventory_prompt_hash_match", (("skill", skill),))] = matched
        new_gauges[("inventory_drift_detected", ())] = report["drift_detected"]
        new_gauges[("inventory_exporter_last_success_timestamp_seconds", ())] = int(now_ts)

        public_report = {
            "status": report["status"],
            "drift_detected": report["drift_detected"],
            "total_drifts": report["total_drifts"],
            "counts": report["counts"],
            "prompt_hash_matches": report["prompt_hash_matches"],
            "drifts": report["drifts"],
            "last_success_timestamp": int(now_ts),
        }
        with self.lock:
            self.gauges = new_gauges
            self.latest_report = public_report

    def render(self):
        def lab(t):
            if not t:
                return ""
            return "{" + ",".join('%s="%s"' % (k, _escape_label(v)) for k, v in t) + "}"

        out = [
            "# HELP inventory_items Count of expected and observed inventory entries per domain.",
            "# TYPE inventory_items gauge",
            "# HELP inventory_item_info Observed inventory item metadata with truncated canonical digest.",
            "# TYPE inventory_item_info gauge",
            "# HELP inventory_drift_items Count of drifted inventory entries by domain and reason.",
            "# TYPE inventory_drift_items gauge",
            "# HELP inventory_drift_total Total drifted inventory entries per domain.",
            "# TYPE inventory_drift_total gauge",
            "# HELP inventory_prompt_hash_match 1 if live prompt SHA-256 matches baseline, 0 if drifted.",
            "# TYPE inventory_prompt_hash_match gauge",
            "# HELP inventory_drift_detected 1 if any inventory or prompt hash drift is detected, 0 if clean.",
            "# TYPE inventory_drift_detected gauge",
            "# HELP inventory_exporter_last_success_timestamp_seconds Unix timestamp of last successful poll.",
            "# TYPE inventory_exporter_last_success_timestamp_seconds gauge",
            "# HELP inventory_exporter_errors_total Total poll errors encountered by the exporter.",
            "# TYPE inventory_exporter_errors_total counter",
        ]
        with self.lock:
            for (n, t), v in sorted(self.gauges.items()):
                out.append("%s%s %s" % (n, lab(t), v))
            for (n, t), v in sorted(self.counters.items()):
                out.append("%s%s %s" % (n, lab(t), v))
            if ("inventory_exporter_errors_total", ()) not in self.counters:
                out.append("inventory_exporter_errors_total 0")
        return "\n".join(out) + "\n"

    def report_json(self):
        with self.lock:
            return json.dumps(self.latest_report, indent=2, sort_keys=True) + "\n"


class Collector:
    def __init__(self, expected_path, observed_path, metrics, prompts_dir="", now=time.time):
        self.expected_path = expected_path
        self.observed_path = observed_path
        self.prompts_dir = prompts_dir
        self.metrics = metrics
        self.now = now

    def poll(self):
        expected = load_snapshot(self.expected_path)
        observed = load_snapshot(self.observed_path)
        observed = resolve_live_prompts(expected, observed, self.prompts_dir)
        report = compare_inventory(expected, observed)
        self.metrics.apply_report(report, self.now())
        return report


def make_server(metrics, host="0.0.0.0", port=9102):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/metrics"):
                body = metrics.render().encode("utf-8")
                ctype = "text/plain; version=0.0.4; charset=utf-8"
            elif self.path.startswith("/inventory"):
                body = metrics.report_json().encode("utf-8")
                ctype = "application/json; charset=utf-8"
            elif self.path.startswith("/healthz") or self.path.startswith("/ready"):
                body = b"ok\n"
                ctype = "text/plain; charset=utf-8"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    return HTTPServer((host, port), Handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", default=os.environ.get("INVENTORY_EXPECTED_PATH", "/etc/inventory/expected.json"))
    parser.add_argument("--observed", default=os.environ.get("INVENTORY_OBSERVED_PATH", "/etc/inventory/observed.json"))
    parser.add_argument("--prompts-dir", default=os.environ.get("INVENTORY_PROMPTS_DIR", ""))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "9102")))
    parser.add_argument("--poll-seconds", type=int, default=int(os.environ.get("POLL_SECONDS", "60")))
    parser.add_argument("--once", action="store_true", help="Run a single inventory/drift poll and exit.")
    parser.add_argument("--check-drift", action="store_true", help="With --once, exit 1 if any drift is detected.")
    args = parser.parse_args(argv)

    metrics = Metrics()
    collector = Collector(args.expected, args.observed, metrics, prompts_dir=args.prompts_dir)

    if args.once:
        try:
            report = collector.poll()
        except Exception as exc:
            print(f"inventory-drift-exporter error: {exc}", file=sys.stderr)
            return 2
        print(metrics.report_json(), end="")
        if args.check_drift and report["drift_detected"]:
            return 1
        return 0

    # Prime metrics before serving traffic so initial scrapes are populated.
    try:
        collector.poll()
    except Exception as exc:
        metrics.inc("inventory_exporter_errors_total")
        print("initial poll failed:", exc, flush=True)

    server = make_server(metrics, port=args.port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        time.sleep(args.poll_seconds)
        try:
            collector.poll()
        except Exception as exc:
            metrics.inc("inventory_exporter_errors_total")
            print("poll failed:", exc, flush=True)


if __name__ == "__main__":
    sys.exit(main())
