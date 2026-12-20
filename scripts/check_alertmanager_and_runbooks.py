#!/usr/bin/env python3
"""Validate Alertmanager routing configuration and Prometheus rule-to-runbook links.

Usage:
  python3 -I scripts/check_alertmanager_and_runbooks.py [--rules-dir DIR] [--runbooks-dir DIR] [--alertmanager-config FILE]
"""
import argparse
import glob
import os
import re
import sys

import yaml

RUNBOOK_URL_PREFIX = (
    "https://github.com/Platform-all-the-things/foundation-observability/blob/main/docs/runbooks/"
)
VALID_SEVERITIES = {"critical", "warning", "info"}
VALID_CATEGORIES = {"security", "engineering"}


def github_slug(heading_text):
    """Compute GitHub-style Markdown anchor slug for a heading."""
    slug = heading_text.strip().lower()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug)
    return slug


def parse_runbook_sections(md_path):
    """Return mapping of heading slug -> non-empty body text for a Markdown runbook."""
    sections = {}
    current_slug = None
    body_lines = []
    with open(md_path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            m = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
            if m:
                if current_slug is not None:
                    sections[current_slug] = "\n".join(body_lines).strip()
                current_slug = github_slug(m.group(1))
                body_lines = []
            elif current_slug is not None:
                body_lines.append(line)
    if current_slug is not None:
        sections[current_slug] = "\n".join(body_lines).strip()
    return sections


def validate_rules_and_runbooks(rules_dir, runbooks_dir):
    """Verify every alert rule in rules_dir links to an existing, non-empty runbook section."""
    problems = []
    rule_files = sorted(glob.glob(os.path.join(rules_dir, "*.yaml")))
    if not rule_files:
        return [f"no rule files found in {rules_dir}"], 0

    runbook_cache = {}
    alert_count = 0

    for rule_file in rule_files:
        rel_rule = os.path.basename(rule_file)
        try:
            with open(rule_file, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh) or {}
        except (OSError, yaml.YAMLError) as exc:
            problems.append(f"{rel_rule}: failed to parse YAML ({exc})")
            continue

        for group in doc.get("groups") or []:
            for rule in group.get("rules") or []:
                alert = rule.get("alert")
                if not alert:
                    continue
                alert_count += 1
                loc = f"{rel_rule}:{alert}"

                labels = rule.get("labels") or {}
                severity = labels.get("severity")
                category = labels.get("category")
                if severity not in VALID_SEVERITIES:
                    problems.append(f"{loc}: invalid or missing severity label {severity!r}")
                if category not in VALID_CATEGORIES:
                    problems.append(f"{loc}: invalid or missing category label {category!r}")

                annotations = rule.get("annotations") or {}
                url = (annotations.get("runbook_url") or "").strip()
                if not url:
                    problems.append(f"{loc}: missing annotations.runbook_url")
                    continue

                if not url.startswith(RUNBOOK_URL_PREFIX):
                    problems.append(
                        f"{loc}: runbook_url {url!r} must start with {RUNBOOK_URL_PREFIX!r}"
                    )
                    continue

                target = url[len(RUNBOOK_URL_PREFIX):]
                if "#" not in target:
                    problems.append(f"{loc}: runbook_url {url!r} must include a #section anchor")
                    continue

                filename, anchor = target.split("#", 1)
                if not filename.endswith(".md") or "/" in filename or ".." in filename or not anchor:
                    problems.append(f"{loc}: malformed runbook target {target!r}")
                    continue

                md_path = os.path.join(runbooks_dir, filename)
                if not os.path.isfile(md_path):
                    problems.append(f"{loc}: runbook file docs/runbooks/{filename} does not exist")
                    continue

                if md_path not in runbook_cache:
                    runbook_cache[md_path] = parse_runbook_sections(md_path)
                sections = runbook_cache[md_path]
                if anchor not in sections:
                    problems.append(
                        f"{loc}: anchor #{anchor} not found in docs/runbooks/{filename}"
                    )
                elif not sections[anchor]:
                    problems.append(
                        f"{loc}: section #{anchor} in docs/runbooks/{filename} is empty"
                    )

    if alert_count == 0:
        problems.append(f"no alert rules found in {rules_dir}")
    return problems, alert_count


def _collect_route_receivers(route, out):
    if not isinstance(route, dict):
        return
    if "receiver" in route:
        out.append(route["receiver"])
    for child in route.get("routes") or []:
        _collect_route_receivers(child, out)


def validate_alertmanager_config(cfg):
    """Validate rendered Alertmanager YAML config structure and receiver references."""
    problems = []
    if not isinstance(cfg, dict):
        return ["alertmanager config must be a YAML mapping"]

    route = cfg.get("route")
    if not isinstance(route, dict) or not route.get("receiver"):
        problems.append("alertmanager config missing root route or root receiver")

    receivers = cfg.get("receivers") or []
    if not isinstance(receivers, list) or not receivers:
        problems.append("alertmanager config has no receivers")
        receiver_names = set()
    else:
        receiver_names = {r.get("name") for r in receivers if isinstance(r, dict) and r.get("name")}

    referenced = []
    if isinstance(route, dict):
        _collect_route_receivers(route, referenced)

    for name in referenced:
        if name not in receiver_names:
            problems.append(f"route references undefined receiver {name!r}")

    required_receivers = {
        "platform-default",
        "security-page",
        "security-ticket",
        "platform-page",
        "platform-ticket",
    }
    missing_receivers = sorted(required_receivers - receiver_names)
    if missing_receivers:
        problems.append(f"missing required receivers: {', '.join(missing_receivers)}")

    if not cfg.get("inhibit_rules"):
        problems.append("alertmanager config must define inhibit_rules")

    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules-dir", default="charts/prometheus/rules")
    parser.add_argument("--runbooks-dir", default="docs/runbooks")
    parser.add_argument("--alertmanager-config", default="")
    args = parser.parse_args(argv)

    problems, count = validate_rules_and_runbooks(args.rules_dir, args.runbooks_dir)
    if args.alertmanager_config:
        try:
            with open(args.alertmanager_config, encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh)
        except (OSError, yaml.YAMLError) as exc:
            problems.append(f"failed to load alertmanager config: {exc}")
        else:
            problems.extend(validate_alertmanager_config(cfg))

    for p in problems:
        print(f"FAIL {p}")
    if problems:
        print(f"alerting-runbooks: FAIL ({len(problems)} problem(s))")
        return 1
    print(f"ok   validated {count} alert rule(s) -> runbook links")
    if args.alertmanager_config:
        print(f"ok   validated Alertmanager config {args.alertmanager_config}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
