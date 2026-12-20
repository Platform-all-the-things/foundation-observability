#!/usr/bin/env bash
# Verification script for charts/jml-sweeper (capabilities A6 / S1.4):
#   1. Unit tests for sweeper.py (dry-run default, explicit revoke, still-owned never touched, CLI guards)
#   2. helm lint and helm template across local, staging, production
#   3. Verify CronJob defaults to dry-run (no --revoke arg) and adds --revoke only when explicitly set
#   4. Negative guard checks (latest tag and empty digest refused)
set -euo pipefail
cd "$(dirname "$0")/.."

echo "==> Step 1: Run JML sweeper unit tests"
python3 -m unittest discover -s tests/jml -v

echo "==> Step 2: helm lint and template matrix"
for env in local staging production; do
  helm lint charts/jml-sweeper -f "charts/jml-sweeper/values-${env}.yaml" >/dev/null
  helm template "jml-${env}" charts/jml-sweeper -f "charts/jml-sweeper/values-${env}.yaml" >/dev/null
  echo "ok   lint+template (${env})"
done

echo "==> Step 3: Verify dry-run default vs explicit --revoke flag"
DEFAULT_RENDER="$(helm template jml-default charts/jml-sweeper -f charts/jml-sweeper/values-local.yaml -s templates/cronjob.yaml)"
if echo "$DEFAULT_RENDER" | grep -q -- '--revoke'; then
  echo "FAIL: default CronJob unexpectedly includes --revoke"
  exit 1
fi
echo "ok   default CronJob runs in dry-run mode (no --revoke)"

REVOKE_RENDER="$(helm template jml-revoke charts/jml-sweeper -f charts/jml-sweeper/values-local.yaml -s templates/cronjob.yaml --set sweeper.revoke=true)"
if ! echo "$REVOKE_RENDER" | grep -q -- '--revoke'; then
  echo "FAIL: explicit sweeper.revoke=true did not render --revoke arg"
  exit 1
fi
echo "ok   explicit sweeper.revoke=true renders --revoke"

echo "==> Step 4: Negative guard checks"
if helm template jml-bad-latest charts/jml-sweeper -f charts/jml-sweeper/values-local.yaml --set image.tag=latest >/dev/null 2>&1; then
  echo "FAIL: latest tag should be refused"
  exit 1
fi
echo "ok   guard: latest tag refused"

if helm template jml-bad-digest charts/jml-sweeper -f charts/jml-sweeper/values-local.yaml --set image.digest= >/dev/null 2>&1; then
  echo "FAIL: empty digest should be refused"
  exit 1
fi
echo "ok   guard: empty digest refused"

echo "jml-sweeper-check: ok"
