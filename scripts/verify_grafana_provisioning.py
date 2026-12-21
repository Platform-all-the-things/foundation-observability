#!/usr/bin/env python3
"""Static validation and live Grafana API verification for provisioned dashboards.

Plain standard library only (run with python3 -I).
"""
import argparse
import glob
import json
import os
import sys
import urllib.request

ALLOWED_DATASOURCES = {"prometheus", "loki", "tempo", "-- Grafana --"}
EXPECTED_DATASOURCE_UIDS = ["loki", "prometheus", "tempo"]


def validate_dashboard_dir(dashboards_dir, expected_count=None):
    """Validate every dashboard JSON file in dashboards_dir.

    Raises ValueError on any schema, filename, duplicate-UID, or datasource error.
    Returns a dict mapping uid -> parsed dashboard object.
    """
    files = sorted(glob.glob(os.path.join(dashboards_dir, "*.json")))
    if not files:
        raise ValueError(f"no dashboard JSON files found in {dashboards_dir}")
    if expected_count is not None and len(files) != expected_count:
        raise ValueError(f"expected {expected_count} dashboards, found {len(files)}")

    seen = {}
    for path in files:
        name = os.path.basename(path)
        try:
            with open(path, encoding="utf-8") as fh:
                dash = json.load(fh)
        except Exception as exc:
            raise ValueError(f"{name}: invalid JSON ({exc})") from exc

        if not isinstance(dash, dict):
            raise ValueError(f"{name}: top-level JSON must be an object")

        uid = dash.get("uid")
        if not isinstance(uid, str) or not uid.strip():
            raise ValueError(f"{name}: missing non-empty string uid")
        if name != f"{uid}.json":
            raise ValueError(f"{name}: filename does not match uid '{uid}.json'")
        if uid in seen:
            raise ValueError(f"{name}: duplicate dashboard uid '{uid}'")

        title = dash.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"{name}: missing non-empty string title")

        schema_version = dash.get("schemaVersion")
        if not isinstance(schema_version, int) or schema_version < 30:
            raise ValueError(f"{name}: schemaVersion must be an int >= 30, got {schema_version!r}")

        panels = dash.get("panels")
        if not isinstance(panels, list) or len(panels) == 0:
            raise ValueError(f"{name}: panels must be a non-empty list")

        for idx, panel in enumerate(panels):
            if not isinstance(panel, dict):
                raise ValueError(f"{name}: panel[{idx}] must be an object")
            panel_ds = panel.get("datasource")
            if isinstance(panel_ds, dict) and panel_ds.get("uid"):
                ds_uid = panel_ds["uid"]
                if ds_uid not in ALLOWED_DATASOURCES:
                    raise ValueError(f"{name}: panel[{idx}] references unknown datasource '{ds_uid}'")
            for t_idx, target in enumerate(panel.get("targets", [])):
                if not isinstance(target, dict):
                    raise ValueError(f"{name}: panel[{idx}].targets[{t_idx}] must be an object")
                t_ds = target.get("datasource")
                if isinstance(t_ds, dict) and t_ds.get("uid"):
                    ds_uid = t_ds["uid"]
                    if ds_uid not in ALLOWED_DATASOURCES:
                        raise ValueError(
                            f"{name}: panel[{idx}].targets[{t_idx}] references unknown datasource '{ds_uid}'"
                        )
                if "expr" in target and (not isinstance(target["expr"], str) or not target["expr"].strip()):
                    raise ValueError(f"{name}: panel[{idx}].targets[{t_idx}] has empty expr")

        seen[uid] = dash

    return seen


def _get_json(url):
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- check script; the Grafana address is passed on the command line
    with urllib.request.urlopen(url, timeout=15) as resp:
        if resp.status != 200:
            raise RuntimeError(f"GET {url} returned HTTP {resp.status}")
        return json.load(resp)


def verify_live_grafana(grafana_url, dashboards_dir, expected_count=None):
    """Verify a live Grafana instance provisioned datasources and all expected dashboards."""
    expected = validate_dashboard_dir(dashboards_dir, expected_count=expected_count)

    health = _get_json(f"{grafana_url}/api/health")
    if health.get("database") != "ok":
        raise RuntimeError(f"grafana health database not ok: {health!r}")
    print(f"ok   grafana health: database={health.get('database')} version={health.get('version')}")

    datasources = _get_json(f"{grafana_url}/api/datasources")
    ds_uids = sorted(d["uid"] for d in datasources)
    if ds_uids != EXPECTED_DATASOURCE_UIDS:
        raise RuntimeError(f"expected datasources {EXPECTED_DATASOURCE_UIDS}, got {ds_uids}")
    print(f"ok   provisioned datasources: {','.join(ds_uids)}")

    search = _get_json(f"{grafana_url}/api/search?type=dash-db")
    loaded_uids = {item["uid"] for item in search}
    missing = sorted(set(expected.keys()) - loaded_uids)
    extra = sorted(loaded_uids - set(expected.keys()))
    if missing:
        raise RuntimeError(f"dashboards missing from Grafana: {missing}")
    if extra:
        raise RuntimeError(f"unexpected dashboards loaded in Grafana: {extra}")

    for uid, spec in sorted(expected.items()):
        payload = _get_json(f"{grafana_url}/api/dashboards/uid/{uid}")
        meta = payload.get("meta", {})
        dash = payload.get("dashboard", {})
        if not meta.get("provisioned"):
            raise RuntimeError(f"dashboard '{uid}' is not marked provisioned in Grafana metadata")
        if dash.get("uid") != uid:
            raise RuntimeError(f"dashboard '{uid}' returned mismatched uid {dash.get('uid')!r}")
        if dash.get("title") != spec["title"]:
            raise RuntimeError(f"dashboard '{uid}' title mismatch: {dash.get('title')!r} != {spec['title']!r}")
        if not dash.get("panels"):
            raise RuntimeError(f"dashboard '{uid}' returned empty panels from Grafana API")
        print(f"ok   provisioned dashboard: {uid} ({len(dash['panels'])} panels)")

    print(f"grafana-provisioning: verified {len(expected)} dashboards and {len(ds_uids)} datasources")


def main():
    parser = argparse.ArgumentParser(description="Validate Grafana dashboards and live provisioning.")
    parser.add_argument("--dashboards", required=True, help="Directory containing dashboard JSON files")
    parser.add_argument("--grafana", help="Optional live Grafana base URL to verify via HTTP API")
    parser.add_argument("--expected-count", type=int, default=None, help="Expected number of dashboard files")
    args = parser.parse_args()

    try:
        if args.grafana:
            verify_live_grafana(args.grafana.rstrip("/"), args.dashboards, expected_count=args.expected_count)
        else:
            dashboards = validate_dashboard_dir(args.dashboards, expected_count=args.expected_count)
            print(f"dashboard-validation: ok ({len(dashboards)} dashboards)")
    except Exception as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
