#!/usr/bin/env bash
# promtool check rules + unit tests for the alert and recording rules. Needs docker.
set -euo pipefail
cd "$(dirname "$0")/.."
IMG="$(python3 -I - <<'PY'
import yaml
v = yaml.safe_load(open("charts/prometheus/values.yaml"))["image"]
print(f'{v["repository"]}@{v["digest"]}')
PY
)"
docker run --rm --entrypoint promtool -v "$PWD:/w:ro" -w /w "$IMG" check rules charts/prometheus/rules/*.yaml
docker run --rm --entrypoint promtool -v "$PWD:/w:ro" -w /w/tests/rules "$IMG" test rules security_test.yaml
echo "rules-check: ok"
