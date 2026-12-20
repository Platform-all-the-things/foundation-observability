#!/usr/bin/env bash
# Negative and consistency checks, run after helm dependency build:
#  - the charts refuse what they must refuse (unpinned image, latest tag, Grafana without an admin
#    secret outside local, a missing adapter)
#  - the committed dashboards equal what dashboards/src generates (dashboards are code)
#  - every dashboard has a unique uid, a title and only known data sources
set -uo pipefail
cd "$(dirname "$0")/.."
fail=0
for c in otel-collector prometheus alertmanager tempo loki grafana delivery-exporter inventory-drift-exporter; do helm dependency build "charts/$c" >/dev/null; done
expect_fail() {
  local why="$1"; shift
  if helm template neg "$@" >/dev/null 2>&1; then echo "FAIL guard     $why (rendered, should be refused)"; fail=1
  else echo "ok   guard     $why"; fi
}
A=(-f adapters/local/values.yaml)
for c in otel-collector prometheus alertmanager tempo loki grafana delivery-exporter inventory-drift-exporter; do
  expect_fail "$c: no adapter file"  "charts/$c" -f "charts/$c/values-local.yaml"
  expect_fail "$c: latest tag"       "charts/$c" "${A[@]}" -f "charts/$c/values-local.yaml" --set image.tag=latest
  expect_fail "$c: unpinned image"   "charts/$c" "${A[@]}" -f "charts/$c/values-local.yaml" --set image.digest=
done
expect_fail "grafana: staging without admin secret" charts/grafana "${A[@]}" -f charts/grafana/values-staging.yaml --set auth.adminPasswordSecret.name=
expect_fail "sandbox profile to production" charts/prometheus "${A[@]}" -f charts/prometheus/values-production.yaml --set global.org.profile=sandbox

# SLO rules are generated from slo/specs by Sloth (needs docker; skipped where docker is absent).
if command -v docker >/dev/null 2>&1; then scripts/build-slos.sh --check || fail=1; fi

# Dashboards are generated: the committed JSON must be what the generator writes.
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
python3 -I dashboards/src/build.py "$tmp" >/dev/null
if diff -r "$tmp" charts/grafana/dashboards >/dev/null; then echo "ok   dashboards are up to date with dashboards/src"
else diff -r "$tmp" charts/grafana/dashboards | head -20; echo "FAIL dashboards are stale: run python3 -I dashboards/src/build.py"; fail=1; fi
python3 -I - <<'PY' || fail=1
import glob, json, sys
seen, bad = set(), 0
for f in sorted(glob.glob("charts/grafana/dashboards/*.json")):
    d = json.load(open(f))
    if d["uid"] in seen or not d.get("title") or d["uid"] + ".json" != f.split("/")[-1]:
        print("FAIL dashboard metadata", f); bad = 1
    seen.add(d["uid"])
    for p in d["panels"]:
        for t in p.get("targets", []):
            uid = (t.get("datasource") or p.get("datasource") or {}).get("uid")
            if uid not in ("prometheus", "tempo", "loki"):
                print("FAIL unknown datasource", f, p.get("title"), uid); bad = 1
print("ok   dashboard metadata and data sources" if not bad else "")
sys.exit(bad)
PY
echo "guard-checks: $([ $fail = 0 ] && echo ok || echo FAIL)"
exit $fail
