#!/usr/bin/env bash
# End-to-end verification of Row 42 (WORM audit export + SIEM export to local sink)
# using real MinIO with S3 Object Lock (COMPLIANCE mode) in Docker + local RFC 5424 syslog sink.
set -euo pipefail
cd "$(dirname "$0")/.."

# MinIO removed community images from Docker Hub/Quay; pgsty/silo is a drop-in MinIO-compatible S3 Object Lock server.
MINIO_IMAGE="docker.io/pgsty/silo:RELEASE.2026-11-09T00-00-00Z@sha256:08ce1505b5eacefbad1ca07159b242b9ce045a11c2817e3bc257b25f77bbc02d"
MINIO_CONTAINER="worm-minio-ci"
MINIO_PORT="19000"
SIEM_PORT="15140"
MINIO_USER="auditadmin"
MINIO_PASS="auditlocalpass"
WORK_DIR="$(mktemp -d)"
SIEM_PID=""

cleanup() {
  if [ -n "$SIEM_PID" ]; then kill "$SIEM_PID" >/dev/null 2>&1 || true; fi
  docker rm -f "$MINIO_CONTAINER" >/dev/null 2>&1 || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

echo "==> Step 0: Run WORM audit exporter and SIEM unit tests"
python3 -I -m unittest discover -s tests/worm -v

echo "==> Step 1: Start local TCP RFC 5424 SIEM sink on 127.0.0.1:${SIEM_PORT}"
python3 -I tools/worm-audit-exporter/siem_sink.py --host 127.0.0.1 --port "$SIEM_PORT" --out "$WORK_DIR/siem.log" &
SIEM_PID=$!
sleep 1

echo "==> Step 2: Start MinIO (Object Lock capable) in Docker"
docker rm -f "$MINIO_CONTAINER" >/dev/null 2>&1 || true
docker run -d --name "$MINIO_CONTAINER" \
  -p "127.0.0.1:${MINIO_PORT}:9000" \
  -e "MINIO_ROOT_USER=${MINIO_USER}" \
  -e "MINIO_ROOT_PASSWORD=${MINIO_PASS}" \
  "$MINIO_IMAGE" server /data >/dev/null

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${MINIO_PORT}/minio/health/live" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
curl -fsS "http://127.0.0.1:${MINIO_PORT}/minio/health/live" >/dev/null
echo "ok   MinIO is live"

echo "==> Step 3: Export 3 hash-chained audit records to MinIO Object Lock bucket + local SIEM sink"
python3 -I tools/worm-audit-exporter/exporter.py export-sample \
  --endpoint "http://127.0.0.1:${MINIO_PORT}" \
  --bucket hold-desk-audit \
  --access-key "$MINIO_USER" \
  --secret-key "$MINIO_PASS" \
  --siem-host 127.0.0.1 \
  --siem-port "$SIEM_PORT" \
  --retain-days 1 \
  --state-out "$WORK_DIR/exported.json"

echo "==> Step 4: Verify all 3 RFC 5424 syslog lines landed in local SIEM sink"
sleep 1
python3 -I - "$WORK_DIR/exported.json" "$WORK_DIR/siem.log" <<'PY'
import json, sys
exported = json.load(open(sys.argv[1], encoding="utf-8"))
lines = [l for l in open(sys.argv[2], encoding="utf-8").read().splitlines() if l.strip()]
assert len(lines) == 3, f"expected 3 SIEM lines, got {len(lines)}"
for line, item in zip(lines, exported):
    rec = item["record"]
    assert line.startswith("<134>1 "), f"not RFC 5424: {line}"
    assert rec["record_hash"] in line, f"missing record_hash in SIEM line: {line}"
    assert rec["correlation_id"] in line, f"missing correlation_id in SIEM line: {line}"
print("ok   all 3 hash-chained records received by local RFC 5424 SIEM sink")
PY

echo "==> Step 5 (negative): Attempt to delete WORM-locked object before retention expires"
FIRST_KEY="$(python3 -I -c "import json; d=json.load(open('$WORK_DIR/exported.json')); print(d[0]['key'])")"
FIRST_VER="$(python3 -I -c "import json; d=json.load(open('$WORK_DIR/exported.json')); print(d[0]['version_id'])")"
python3 -I tools/worm-audit-exporter/exporter.py try-delete \
  --endpoint "http://127.0.0.1:${MINIO_PORT}" \
  --bucket hold-desk-audit \
  --access-key "$MINIO_USER" \
  --secret-key "$MINIO_PASS" \
  --key "$FIRST_KEY" \
  --version-id "$FIRST_VER"
echo "ok   negative: MinIO refused deletion before retention with HTTP 403"

echo "==> Step 6 (negative): Tamper with record #2 and verify hash chain fails loudly"
python3 -I - "$WORK_DIR/exported.json" "$WORK_DIR/tampered.json" <<'PY'
import json, sys
exported = json.load(open(sys.argv[1], encoding="utf-8"))
records = [e["record"] for e in exported]
records[1]["actor"] = "tampered-actor"
json.dump(records, open(sys.argv[2], "w", encoding="utf-8"))
PY
if python3 -I tools/worm-audit-exporter/exporter.py verify-file --file "$WORK_DIR/tampered.json" >/dev/null 2>&1; then
  echo "FAIL: tampered audit chain should have been refused" >&2
  exit 1
else
  echo "ok   negative: tampered audit chain refused loudly"
fi

echo "==> Step 7: Anchor the backend's audit chain head in the WORM store, then prove history changes against it"
CHAIN="tests/worm/fixtures/backend-audit-entries.json"
EXP=(--endpoint "http://127.0.0.1:${MINIO_PORT}" --bucket hold-desk-audit --access-key "$MINIO_USER" --secret-key "$MINIO_PASS")
python3 -I tools/worm-audit-exporter/exporter.py anchor "${EXP[@]}" --siem-host 127.0.0.1 --siem-port "$SIEM_PORT" --retain-days 1 --chain "$CHAIN" --state-out "$WORK_DIR/anchor.json"
python3 -I tools/worm-audit-exporter/exporter.py check-anchor "${EXP[@]}" --chain "$CHAIN" --state "$WORK_DIR/anchor.json"
echo "ok   the backend chain verifies and contains the anchored head read back from the WORM store"
sleep 1
grep -q "backend_audit_anchor" "$WORK_DIR/siem.log" || { echo "FAIL: the anchor never reached the SIEM sink" >&2; exit 1; }
echo "ok   the anchor was forwarded to the SIEM"
python3 -I - "$CHAIN" "$WORK_DIR/truncated.json" "$WORK_DIR/edited.json" <<'PY'
import json, sys
e = json.load(open(sys.argv[1], encoding="utf-8"))
json.dump(e[:3], open(sys.argv[2], "w", encoding="utf-8"))
e[1]["by"] = "mallory"
json.dump(e, open(sys.argv[3], "w", encoding="utf-8"))
PY
for bad in truncated edited; do
  if python3 -I tools/worm-audit-exporter/exporter.py check-anchor "${EXP[@]}" --chain "$WORK_DIR/$bad.json" --state "$WORK_DIR/anchor.json" >/dev/null 2>&1; then
    echo "FAIL: a $bad backend chain was accepted against the anchor" >&2; exit 1
  fi
done
echo "ok   negative: a truncated or edited backend chain is refused against the anchor"
if python3 -I tools/worm-audit-exporter/exporter.py anchor "${EXP[@]}" --siem-host 127.0.0.1 --siem-port "$SIEM_PORT" --chain "$WORK_DIR/edited.json" --state-out "$WORK_DIR/x.json" >/dev/null 2>&1; then
  echo "FAIL: a chain that does not verify was anchored" >&2; exit 1
fi
echo "ok   negative: a chain that does not verify is never anchored"

echo "worm-siem-docker-check: ok"
