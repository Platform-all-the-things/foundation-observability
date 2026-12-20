#!/usr/bin/env bash
# The collector chart's redaction pipeline, run for real: render the chart, keep its processors and pipelines, send OTLP
# traces and logs containing personal data to the pinned collector image, and read what it would export. Personal data
# must be masked; harmless attributes must pass untouched; and with redaction disabled the same input must pass through
# (so the check is not vacuous). Needs helm, python3 with PyYAML, docker, curl.
set -euo pipefail
cd "$(dirname "$0")/.."
WORK="$(mktemp -d)"; chmod 777 "$WORK"
IMG="$(python3 -I -c 'import yaml;v=yaml.safe_load(open("charts/otel-collector/values.yaml"))["image"];print(v["repository"]+"@"+v["digest"])')"
ok()  { echo "ok   $1"; }
die() { echo "FAIL $1"; docker logs redaction-test 2>&1 | tail -30 || true; exit 1; }
trap 'docker rm -f redaction-test >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT

run_with() { # label helm-args...
  local label="$1"; shift
  helm dependency build charts/otel-collector >/dev/null
  helm template o charts/otel-collector -n foundation-observability -f adapters/local/values.yaml -f charts/otel-collector/values-local.yaml "$@" \
    | python3 -I scripts/extract_configs.py "$WORK/$label"
  python3 -I - "$WORK/$label/o-otel-collector-config/config.yaml" "$WORK/$label.yaml" <<'PY'
import sys, yaml
c = yaml.safe_load(open(sys.argv[1]))
c["exporters"] = {"file/out": {"path": "/out/" + sys.argv[2].split("/")[-1].replace(".yaml", ".json")}}
for p in c["service"]["pipelines"].values():
    p["exporters"] = ["file/out"]
    p["processors"] = [x for x in p["processors"] if x != "filter/required-attributes"]
yaml.safe_dump(c, open(sys.argv[2], "w"))
PY
  rm -f "$WORK/$label.json"; : >"$WORK/$label.json"; chmod 666 "$WORK/$label.json"
  docker rm -f redaction-test >/dev/null 2>&1 || true
  docker run -d --name redaction-test -p 14318:4318 -v "$WORK/$label.yaml:/etc/otelcol/config.yaml:ro" -v "$WORK:/out" "$IMG" --config=/etc/otelcol/config.yaml >/dev/null
  for i in $(seq 1 30); do curl -s -o /dev/null -X POST localhost:14318/v1/traces -H 'content-type: application/json' -d '{}' && break; sleep 1; done
  local now; now=$(date +%s)000000000
  curl -fs -X POST localhost:14318/v1/traces -H 'content-type: application/json' -d '{"resourceSpans":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":"svc"}}]},"scopeSpans":[{"spans":[{"traceId":"5b8efff798038103d269b633813fc60c","spanId":"eee19b7ec3c1b174","name":"op","kind":1,"startTimeUnixNano":"'"$now"'","endTimeUnixNano":"'"$now"'","attributes":[{"key":"who","value":{"stringValue":"jane.doe@example.com"}},{"key":"acct","value":{"stringValue":"ACCT-99887766"}},{"key":"phone","value":{"stringValue":"+65 6123 4567"}},{"key":"stage","value":{"stringValue":"credit"}}]}]}]}]}' >/dev/null
  curl -fs -X POST localhost:14318/v1/logs -H 'content-type: application/json' -d '{"resourceLogs":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":"svc"}}]},"scopeLogs":[{"logRecords":[{"timeUnixNano":"'"$now"'","severityText":"INFO","body":{"stringValue":"customer lookup"},"attributes":[{"key":"user","value":{"stringValue":"jane.doe@example.com"}},{"key":"iban","value":{"stringValue":"DE89370400440532013000"}}]}]}]}]}' >/dev/null
  for i in $(seq 1 30); do [ "$(grep -c . "$WORK/$label.json" || true)" -ge 2 ] && break; sleep 1; done
  docker rm -f redaction-test >/dev/null
}

run_with on
out="$(cat "$WORK/on.json")"
[ -n "$out" ] || die "nothing was exported with redaction on"
for leak in "jane.doe@example.com" "ACCT-99887766" "6123 4567" "DE89370400440532013000"; do
  echo "$out" | grep -qF "$leak" && die "$leak was exported unmasked"
done
echo "$out" | grep -q '"credit"' || die "a harmless attribute was changed or dropped"
echo "$out" | grep -q 'customer lookup' || die "the log body was lost"
ok "personal data (email, account, IBAN, phone) is masked in exported traces and logs; harmless attributes pass"

run_with off --set redaction.enabled=false
out="$(cat "$WORK/off.json")"
echo "$out" | grep -qF "jane.doe@example.com" || die "control run: with redaction disabled the email should pass through (check is vacuous)"
ok "control: with redaction disabled the same input is exported as sent"
echo "redaction-check: ok"
