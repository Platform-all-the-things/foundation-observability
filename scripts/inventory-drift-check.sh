#!/usr/bin/env bash
# Capability 4.4 / S5.1 verification:
#  1. Unit + HTTP + negative drift tests (tests/inventory)
#  2. Render chart and extract bundled expected.json, observed.json, and prompt files
#  3. Positive: bundled chart snapshots pass --once --check-drift cleanly
#  4. Negative: tampering with a rendered prompt file fails --once --check-drift with prompt_hash_mismatch
set -euo pipefail
cd "$(dirname "$0")/.."

echo "=== 1. Inventory drift exporter unit and HTTP tests ==="
python3 -I -m unittest discover -s tests/inventory -v

echo "=== 2. Render inventory-drift-exporter chart and verify bundled snapshots ==="
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

helm dependency build charts/inventory-drift-exporter >/dev/null
helm template inv charts/inventory-drift-exporter \
  -n foundation-observability \
  -f adapters/local/values.yaml \
  -f charts/inventory-drift-exporter/values-local.yaml > "$WORK/rendered.yaml"

python3 - "$WORK/rendered.yaml" "$WORK/bundle" <<'PY'
import os, sys, yaml

docs = list(yaml.safe_load_all(open(sys.argv[1], encoding="utf-8")))
out = sys.argv[2]
os.makedirs(os.path.join(out, "prompts"), exist_ok=True)
found = set()
for d in docs:
    if not isinstance(d, dict) or d.get("kind") != "ConfigMap":
        continue
    name = (d.get("metadata") or {}).get("name", "")
    data = d.get("data") or {}
    if name.endswith("-data"):
        for k, v in data.items():
            with open(os.path.join(out, k), "w", encoding="utf-8") as fh:
                fh.write(v)
            found.add(k)
    elif name.endswith("-prompts"):
        for k, v in data.items():
            with open(os.path.join(out, "prompts", k), "w", encoding="utf-8") as fh:
                fh.write(v)
            found.add("prompts/" + k)

assert "expected.json" in found and "observed.json" in found, f"missing snapshot data: {found}"
assert "prompts/hold-desk-credit.md" in found, f"missing prompt file: {found}"
print("ok   extracted bundled snapshots and prompt files from rendered chart")
PY

echo "=== 3. Positive: rendered chart baseline matches live prompt hashes ==="
python3 -I charts/inventory-drift-exporter/files/exporter.py \
  --once --check-drift \
  --expected "$WORK/bundle/expected.json" \
  --observed "$WORK/bundle/observed.json" \
  --prompts-dir "$WORK/bundle/prompts" > "$WORK/clean.json"
grep -q '"status": "clean"' "$WORK/clean.json"
echo "ok   bundled chart baseline clean"

echo "=== 4. Negative: drifted prompt file on disk is detected and refused ==="
printf '\nDrifted prompt instruction appended at runtime.\n' >> "$WORK/bundle/prompts/hold-desk-credit.md"
if python3 -I charts/inventory-drift-exporter/files/exporter.py \
  --once --check-drift \
  --expected "$WORK/bundle/expected.json" \
  --observed "$WORK/bundle/observed.json" \
  --prompts-dir "$WORK/bundle/prompts" > "$WORK/drifted.json" 2>&1; then
  cat "$WORK/drifted.json"
  echo "FAIL negative test: drifted prompt hash was NOT detected"
  exit 1
fi
grep -q '"prompt_hash_mismatch"' "$WORK/drifted.json"
echo "ok   negative test (drifted prompt hash detected and refused)"

echo "inventory-drift-check: ok"
