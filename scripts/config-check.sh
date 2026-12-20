#!/usr/bin/env bash
# Run each product's own config validator on the configuration the charts render:
#   promtool check config + check rules, otelcol validate, tempo -config.verify, loki -verify-config.
# Needs helm, python3 with PyYAML, and docker (the pinned images are the validators).
# Usage: scripts/config-check.sh [environment]   (default local)
set -euo pipefail
cd "$(dirname "$0")/.."
ENV="${1:-local}"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
fail=0
img() { # chart -> repository@digest from the chart's values
  python3 -I - "$1" <<'PY'
import sys, yaml
v = yaml.safe_load(open(f"charts/{sys.argv[1]}/values.yaml"))["image"]
print(f'{v["repository"]}@{v["digest"]}')
PY
}
render() { # chart [extra helm args]
  local c="$1"; shift
  helm dependency build "charts/$c" >/dev/null
  helm template "$c" "charts/$c" -n foundation-observability -f adapters/local/values.yaml \
    -f "charts/$c/values-$ENV.yaml" "$@" | python3 -I scripts/extract_configs.py "$WORK/$c"
}
run() { # label cmd...
  local label="$1"; shift
  if "$@" >"$WORK/out.txt" 2>&1; then echo "ok   $label"; else cat "$WORK/out.txt"; echo "FAIL $label"; fail=1; fi
}
for c in prometheus alertmanager otel-collector tempo loki; do render "$c"; done

P="$(img prometheus)"
run "promtool check config + rules" docker run --rm --entrypoint sh -v "$WORK/prometheus/prometheus-config:/etc/prometheus:ro" "$P" \
  -c 'promtool check config /etc/prometheus/prometheus.yml'
run "amtool check-config" docker run --rm --entrypoint amtool -v "$WORK/alertmanager/alertmanager-config:/etc/alertmanager:ro" "$(img alertmanager)" \
  check-config /etc/alertmanager/alertmanager.yml
run "otelcol validate" docker run --rm -v "$WORK/otel-collector/otel-collector-config:/etc/otelcol:ro" "$(img otel-collector)" \
  validate --config=/etc/otelcol/config.yaml
run "tempo config verify" docker run --rm -v "$WORK/tempo/tempo-config:/etc/tempo:ro" "$(img tempo)" \
  -config.file=/etc/tempo/tempo.yaml -config.verify=true
run "loki verify-config" docker run --rm -v "$WORK/loki/loki-config:/etc/loki:ro" "$(img loki)" \
  -config.file=/etc/loki/loki.yaml -verify-config=true
echo "config-check: $([ $fail = 0 ] && echo ok || echo FAIL)"
exit $fail
