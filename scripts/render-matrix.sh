#!/usr/bin/env bash
# Local run of what CI runs: the governance render matrix (lint, render, schema, policy for local,
# GKE, AKS and EKS) plus this repo's guard checks.
# Usage: scripts/render-matrix.sh   (GOVERNANCE_DIR defaults to ../governance-org)
set -euo pipefail
cd "$(dirname "$0")/.."
GOVERNANCE_DIR="${GOVERNANCE_DIR:-../governance-org}"
[ -x "$GOVERNANCE_DIR/tools/helm_render_matrix.sh" ] || { echo "clone governance-org next to this repo or set GOVERNANCE_DIR"; exit 2; }
"$GOVERNANCE_DIR/tools/helm_render_matrix.sh" . adapters
scripts/guard-checks.sh
