#!/usr/bin/env bash
# Verify Grafana dashboard provisioning end-to-end:
#   1. Static generator drift, schema, datasource, and negative validator tests.
#   2. Live read-only Grafana container (pinned chart image) with rendered provisioning
#      configs and all 11 dashboards verified via Grafana HTTP API.
#   3. Negative live test: corrupt dashboard fails provisioning verification.
set -euo pipefail
cd "$(dirname "$0")/.."

WORK="$(mktemp -d)"
GRAFANA_GOOD="grafana-prov-good"
GRAFANA_BAD="grafana-prov-bad"
PORT_GOOD="${GRAFANA_PROV_PORT:-13001}"
PORT_BAD="${GRAFANA_PROV_BAD_PORT:-13002}"

cleanup() {
  docker rm -f "$GRAFANA_GOOD" "$GRAFANA_BAD" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
docker rm -f "$GRAFANA_GOOD" "$GRAFANA_BAD" >/dev/null 2>&1 || true

echo "==> Step 1: Static generator drift, schema, and negative validator unit tests"
python3 -I -m unittest discover -s tests/dashboards -v

echo "==> Step 2: Resolve pinned Grafana image and provisioning config"
GRAFANA_IMAGE="$(python3 -I - <<'PY'
import re
text = open("charts/grafana/values.yaml", encoding="utf-8").read()
repo = re.search(r'^\s*repository:\s*(\S+)', text, re.M).group(1).strip('"\'')
digest = re.search(r'^\s*digest:\s*(\S+)', text, re.M).group(1).strip('"\'')
print(f"{repo}@{digest}")
PY
)"
echo "using pinned image: $GRAFANA_IMAGE"

mkdir -p "$WORK/prov/datasources" "$WORK/prov/dashboards" "$WORK/dashboards"

if command -v helm >/dev/null 2>&1 && python3 -I -c "import yaml" >/dev/null 2>&1; then
  helm dependency build charts/grafana >/dev/null
  helm template grafana charts/grafana -n foundation-observability \
    -f adapters/local/values.yaml -f charts/grafana/values-local.yaml > "$WORK/manifest.yaml"
  python3 -I scripts/extract_configs.py "$WORK/cm" < "$WORK/manifest.yaml"
  cp "$WORK/cm/grafana-provisioning/datasources.yaml" "$WORK/prov/datasources/"
  cp "$WORK/cm/grafana-provisioning/dashboards.yaml" "$WORK/prov/dashboards/"
  cp "$WORK/cm/grafana-dashboards/"*.json "$WORK/dashboards/"
  echo "ok   rendered provisioning and dashboard ConfigMaps via helm template"
else
  # Fallback when helm/PyYAML are absent locally: extract static files directly.
  python3 -I - "$WORK/prov" <<'PY'
import os, re, sys
tpl = open("charts/grafana/templates/configmap-provisioning.yaml", encoding="utf-8").read()
tpl = tpl.replace("{{ .Values.datasources.prometheus }}", "http://prometheus:9090")
tpl = tpl.replace("{{ .Values.datasources.tempo }}", "http://tempo:3200")
tpl = tpl.replace("{{ .Values.datasources.loki }}", "http://loki:3100")
tpl = tpl.replace("$${__value.raw}", "${__value.raw}")
ds_block = re.search(r'  datasources\.yaml: \|\n(.*?)\n  dashboards\.yaml: \|', tpl, re.S).group(1)
db_block = re.search(r'  dashboards\.yaml: \|\n(.*)\Z', tpl, re.S).group(1)
strip4 = lambda s: "\n".join(line[4:] if line.startswith("    ") else line for line in s.splitlines()) + "\n"
open(os.path.join(sys.argv[1], "datasources", "datasources.yaml"), "w", encoding="utf-8").write(strip4(ds_block))
open(os.path.join(sys.argv[1], "dashboards", "dashboards.yaml"), "w", encoding="utf-8").write(strip4(db_block))
PY
  cp charts/grafana/dashboards/*.json "$WORK/dashboards/"
  echo "ok   extracted provisioning config and 11 dashboards"
fi

wait_grafana() {
  local port="$1"
  for _ in $(seq 1 40); do
    if curl -fsS "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

echo "==> Step 3 (positive): Start read-only Grafana container and verify all 11 provisioned dashboards"
docker run -d --name "$GRAFANA_GOOD" \
  --user 472:472 --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /var/lib/grafana:uid=472,gid=472 --tmpfs /tmp \
  -e GF_PATHS_PROVISIONING=/etc/grafana-provisioning \
  -e GF_PATHS_PLUGINS=/var/lib/grafana/plugins \
  -e GF_ANALYTICS_REPORTING_ENABLED=false \
  -e GF_ANALYTICS_CHECK_FOR_UPDATES=false \
  -e GF_NEWS_NEWS_FEED_ENABLED=false \
  -e GF_USERS_ALLOW_SIGN_UP=false \
  -e GF_AUTH_ANONYMOUS_ENABLED=true \
  -e GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer \
  -e GF_AUTH_DISABLE_LOGIN_FORM=true \
  -v "$WORK/prov:/etc/grafana-provisioning:ro" \
  -v "$WORK/dashboards:/var/lib/grafana-dashboards:ro" \
  -p "${PORT_GOOD}:3000" \
  "$GRAFANA_IMAGE" >/dev/null

wait_grafana "$PORT_GOOD" || { docker logs "$GRAFANA_GOOD"; exit 1; }
python3 -I scripts/verify_grafana_provisioning.py \
  --grafana "http://127.0.0.1:${PORT_GOOD}" \
  --dashboards "$WORK/dashboards" \
  --expected-count 11

echo "==> Step 4 (negative): Missing/corrupt dashboard must fail live provisioning verification"
mkdir -p "$WORK/bad-dashboards"
cp "$WORK/dashboards/eng-service-health.json" "$WORK/bad-dashboards/"
printf '{"uid": "corrupt-dash",' > "$WORK/bad-dashboards/corrupt-dash.json"

docker run -d --name "$GRAFANA_BAD" \
  --user 472:472 --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /var/lib/grafana:uid=472,gid=472 --tmpfs /tmp \
  -e GF_PATHS_PROVISIONING=/etc/grafana-provisioning \
  -e GF_PATHS_PLUGINS=/var/lib/grafana/plugins \
  -e GF_ANALYTICS_REPORTING_ENABLED=false \
  -e GF_ANALYTICS_CHECK_FOR_UPDATES=false \
  -e GF_NEWS_NEWS_FEED_ENABLED=false \
  -e GF_USERS_ALLOW_SIGN_UP=false \
  -e GF_AUTH_ANONYMOUS_ENABLED=true \
  -e GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer \
  -e GF_AUTH_DISABLE_LOGIN_FORM=true \
  -v "$WORK/prov:/etc/grafana-provisioning:ro" \
  -v "$WORK/bad-dashboards:/var/lib/grafana-dashboards:ro" \
  -p "${PORT_BAD}:3000" \
  "$GRAFANA_IMAGE" >/dev/null

wait_grafana "$PORT_BAD" || { docker logs "$GRAFANA_BAD"; exit 1; }
if python3 -I scripts/verify_grafana_provisioning.py \
  --grafana "http://127.0.0.1:${PORT_BAD}" \
  --dashboards "$WORK/dashboards" \
  --expected-count 11 >"$WORK/neg.log" 2>&1; then
  echo "FAIL: verifier unexpectedly passed against Grafana with missing/corrupt dashboards"
  exit 1
fi
grep -q 'dashboards missing from Grafana' "$WORK/neg.log" || {
  cat "$WORK/neg.log"
  echo "FAIL: expected missing-dashboard refusal message"
  exit 1
}
echo "ok   negative live provisioning test properly failed on missing/corrupt dashboards"
echo "dashboard-provisioning-check: ok"
