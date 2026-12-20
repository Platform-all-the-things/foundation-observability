#!/usr/bin/env bash
# End-to-end run of the stack with plain docker (no cluster needed): the pinned images start with
# exactly the configuration the charts render, read-only root filesystems and the chart's uids,
# synthetic telemetry flows through the collector, and the dashboards' queries are checked.
#   scripts/e2e-docker.sh up      start the stack and the synthetic producer
#   scripts/e2e-docker.sh check   verify pipelines and run every dashboard query
#   scripts/e2e-docker.sh down    remove everything
# Needs helm, docker, python3 with PyYAML.
set -euo pipefail
cd "$(dirname "$0")/.."
NET=obs-e2e
WORK="${E2E_WORK:-/tmp/obs-e2e}"
GRAFANA_PORT="${GRAFANA_PORT:-3000}"
PROM_PORT="${PROM_PORT:-9090}"

render() { # chart [helm args] -> manifest on stdout
  local c="$1"; shift
  helm dependency build "charts/$c" >/dev/null
  helm template "$c" "charts/$c" -n foundation-observability -f adapters/local/values.yaml -f "charts/$c/values-local.yaml" "$@"
}
args_of() { python3 -I scripts/e2e_args.py; }

start() { # chart user datadir [extra docker args] -- [helm args]
  local c="$1" user="$2" data="$3"; shift 3
  local dargs=() hargs=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do dargs+=("$1"); shift; done
  [ $# -gt 0 ] && shift; hargs=("$@")
  rm -rf "$WORK/$c"; mkdir -p "$WORK/$c"
  render "$c" "${hargs[@]}" > "$WORK/$c/manifest.yaml"
  python3 -I scripts/extract_configs.py "$WORK/$c/cm" < "$WORK/$c/manifest.yaml"
  local image=""; local cargs=(); local envs=()
  while IFS= read -r line; do
    case "$line" in
      IMAGE=*) image="${line#IMAGE=}";;
      ARG=*) cargs+=("${line#ARG=}");;
      ENV=*) envs+=(-e "${line#ENV=}");;
    esac
  done < <(args_of < "$WORK/$c/manifest.yaml")
  docker rm -f "$c" >/dev/null 2>&1 || true
  docker run -d --name "$c" --network "$NET" --network-alias "$c" --user "$user" --read-only \
    --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs "$data:uid=${user%%:*},gid=${user%%:*},mode=0755" --tmpfs /tmp \
    "${envs[@]}" "${dargs[@]}" "$image" "${cargs[@]}" >/dev/null
  echo "started $c"
}

up() {
  docker network create "$NET" >/dev/null 2>&1 || true
  mkdir -p "$WORK"
  start loki 10001:10001 /loki -v "$WORK/loki/cm/loki-config:/etc/loki:ro" --
  start tempo 10001:10001 /var/tempo -v "$WORK/tempo/cm/tempo-config:/etc/tempo:ro" --
  start prometheus 65534:65534 /prometheus -v "$WORK/prometheus/cm/prometheus-config:/etc/prometheus:ro" -p "$PROM_PORT:9090" -- \
    --set kubernetesDiscovery.enabled=false --set-json 'platformApps=[]' \
    --set-json 'extraScrapeConfigs=[{"job_name":"litellm","static_configs":[{"targets":["synthetic:9100"]}]},{"job_name":"agentgateway","static_configs":[{"targets":["synthetic:9100"]}]},{"job_name":"holddesk","static_configs":[{"targets":["synthetic:9100"]}]},{"job_name":"delivery-exporter","static_configs":[{"targets":["synthetic:9100"]}]}]'
  start otel-collector 10001:10001 /var/otel -v "$WORK/otel-collector/cm/otel-collector-config:/etc/otelcol:ro" -p 4318:4318 --
  # Grafana wants provisioning in subdirectories; the chart maps the keys with volume items.
  render grafana > "$WORK/grafana-manifest.yaml"
  rm -rf "$WORK/grafana"; mkdir -p "$WORK/grafana"
  python3 -I scripts/extract_configs.py "$WORK/grafana/cm" < "$WORK/grafana-manifest.yaml"
  mkdir -p "$WORK/grafana/prov/datasources" "$WORK/grafana/prov/dashboards"
  cp "$WORK/grafana/cm/grafana-provisioning/datasources.yaml" "$WORK/grafana/prov/datasources/"
  cp "$WORK/grafana/cm/grafana-provisioning/dashboards.yaml" "$WORK/grafana/prov/dashboards/"
  local image=""; local envs=()
  while IFS= read -r line; do
    case "$line" in IMAGE=*) image="${line#IMAGE=}";; ENV=*) envs+=(-e "${line#ENV=}");; esac
  done < <(args_of < "$WORK/grafana-manifest.yaml")
  docker rm -f grafana >/dev/null 2>&1 || true
  docker run -d --name grafana --network "$NET" --network-alias grafana --user 472:472 --read-only \
    --cap-drop ALL --security-opt no-new-privileges --tmpfs /var/lib/grafana:uid=472,gid=472 --tmpfs /tmp \
    -e GF_AUTH_ANONYMOUS_ENABLED=true -e GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer -e GF_AUTH_DISABLE_LOGIN_FORM=true \
    "${envs[@]}" -v "$WORK/grafana/prov:/etc/grafana-provisioning:ro" \
    -v "$PWD/charts/grafana/dashboards:/var/lib/grafana-dashboards:ro" -p "$GRAFANA_PORT:3000" "$image" >/dev/null
  echo "started grafana"
  docker rm -f synthetic >/dev/null 2>&1 || true
  docker run -d --name synthetic --network "$NET" --network-alias synthetic -v "$PWD/tools/synthetic:/s:ro" \
    python:3.13-slim python -I /s/synthetic.py --collector http://otel-collector:4318 --metrics-port 9100 --rate 3 >/dev/null
  echo "started synthetic producer"
}

down() {
  for c in synthetic grafana otel-collector prometheus tempo loki; do docker rm -f "$c" >/dev/null 2>&1 || true; done
  docker network rm "$NET" >/dev/null 2>&1 || true
  echo "removed"
}

check() { python3 -I scripts/check_stack.py --prometheus "http://localhost:$PROM_PORT" --grafana "http://localhost:$GRAFANA_PORT" --dashboards charts/grafana/dashboards; }

case "${1:-}" in
  up) up;;
  check) check;;
  down) down;;
  *) echo "usage: $0 up|check|down"; exit 2;;
esac
