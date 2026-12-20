#!/usr/bin/env bash
# Capability 7.3 verification:
#  1. Render charts/alertmanager across local, staging, production and validate with amtool check-config.
#  2. Verify Alertmanager routing decisions with amtool config routes test.
#  3. Verify every Prometheus alert rule links to an existing runbook section.
#  4. Run unit + negative tests (rule without runbook_url, broken anchor, undefined receiver).
set -euo pipefail
cd "$(dirname "$0")/.."

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

AM_IMG="$(python3 -I - <<'PY'
import yaml
v = yaml.safe_load(open("charts/alertmanager/values.yaml"))["image"]
print(f'{v["repository"]}@{v["digest"]}')
PY
)"

helm dependency build charts/alertmanager >/dev/null

for env in local staging production; do
  env_dir="$WORK/$env"
  mkdir -p "$env_dir"
  helm template alertmanager charts/alertmanager -n foundation-observability \
    -f adapters/local/values.yaml \
    -f "charts/alertmanager/values-$env.yaml" \
    | python3 -I scripts/extract_configs.py "$env_dir"

  docker run --rm --entrypoint amtool \
    -v "$env_dir/alertmanager-config:/etc/alertmanager:ro" \
    "$AM_IMG" check-config /etc/alertmanager/alertmanager.yml

  python3 -I scripts/check_alertmanager_and_runbooks.py \
    --alertmanager-config "$env_dir/alertmanager-config/alertmanager.yml"
done

check_route() {
  local expected="$1"; shift
  local actual
  actual="$(docker run --rm --entrypoint amtool \
    -v "$WORK/production/alertmanager-config:/etc/alertmanager:ro" \
    "$AM_IMG" config routes test --config.file=/etc/alertmanager/alertmanager.yml "$@" | tr -d '\r\n')"
  if [ "$actual" != "$expected" ]; then
    echo "FAIL route ($*) -> got '$actual', expected '$expected'"
    exit 1
  fi
  echo "ok   route ($*) -> $actual"
}

check_route "security-page"   category=security severity=critical alertname=UnapprovedHoldRelease
check_route "security-ticket" category=security severity=warning alertname=GatewayDenySpike
check_route "platform-page"   category=engineering severity=critical alertname=CollectorExportFailing
check_route "platform-ticket" category=engineering severity=warning alertname=ScrapeTargetDown
check_route "platform-default" category=other severity=info alertname=InformationalHeartbeat

python3 -I -m unittest discover -s tests/alerting -v
echo "alerting-check: ok"
