#!/usr/bin/env bash
# End-to-end OpenTelemetry verification on kind:
#   1. Installs tempo, prometheus, and otel-collector charts in a PodSecurity restricted namespace.
#   2. Deploys the faithful Hold Desk backend harness with OTLP export on and Prometheus scrape annotations.
#   3. Drives a hold recommendation + approval flow and asserts:
#      - Backend spans (invoke_agent + execute_tool + all 6 required resource attributes) arrive in Tempo.
#      - holddesk_* metrics arrive in Prometheus.
#   4. Negative tests:
#      - A span missing required org.* attributes is dropped by the collector (filter drop counter increments)
#        and fails the Tempo contract check.
#      - A service exporting to the wrong OTLP endpoint produces no traces in Tempo and fails the check.
set -euo pipefail
cd "$(dirname "$0")/.."

NAMESPACE="${OTEL_TEST_NAMESPACE:-foundation-observability}"
NODE_IMAGE="docker.io/library/node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400"
TEMPO_PORT="${TEMPO_LOCAL_PORT:-13200}"
PROM_PORT="${PROM_LOCAL_PORT:-19090}"
OTEL_HTTP_PORT="${OTEL_LOCAL_HTTP_PORT:-14318}"
OTEL_METRICS_PORT="${OTEL_LOCAL_METRICS_PORT:-18888}"
BACKEND_PORT="${BACKEND_LOCAL_PORT:-18080}"
BAD_EP_PORT="${BAD_EP_LOCAL_PORT:-18081}"

PIDS=()
cleanup() {
  for p in "${PIDS[@]}"; do
    kill "$p" >/dev/null 2>&1 || true
  done
}
trap cleanup EXIT

echo "==> Step 1: Create restricted namespace and install tempo, prometheus, otel-collector"
kubectl get namespace "$NAMESPACE" >/dev/null 2>&1 || kubectl create namespace "$NAMESPACE"
kubectl label namespace "$NAMESPACE" pod-security.kubernetes.io/enforce=restricted --overwrite

for c in tempo prometheus otel-collector; do
  helm dependency build "charts/$c" >/dev/null
  helm upgrade --install "$c" "charts/$c" -n "$NAMESPACE" \
    -f adapters/local/values.yaml -f "charts/$c/values-local.yaml" --wait --timeout 5m
done

helm test otel-collector -n "$NAMESPACE" --timeout 2m

echo "==> Step 2: Deploy Hold Desk backend harness (valid OTLP + wrong-endpoint negative pod)"
kubectl -n "$NAMESPACE" create configmap hold-desk-otel-harness \
  --from-file=hold_desk_harness.mjs=tests/otel/hold_desk_harness.mjs \
  --dry-run=client -o yaml | kubectl apply -f -

cat <<EOF | kubectl -n "$NAMESPACE" apply -f -
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hold-desk-backend-harness
  labels:
    app.kubernetes.io/name: hold-desk-backend
    org.profile: release
    org.owner: platform-foundation
    org.repo: release-hold-desk-backend
spec:
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: hold-desk-backend
  template:
    metadata:
      labels:
        app.kubernetes.io/name: hold-desk-backend
        org.profile: release
        org.owner: platform-foundation
        org.repo: release-hold-desk-backend
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: "8080"
        prometheus.io/path: "/metrics"
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        fsGroup: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: backend
          image: ${NODE_IMAGE}
          args: ["node", "/opt/harness/hold_desk_harness.mjs"]
          ports:
            - name: http
              containerPort: 8080
          env:
            - name: PORT
              value: "8080"
            - name: OTEL_EXPORTER_OTLP_ENDPOINT
              value: "http://otel-collector:4318"
            - name: OTEL_SERVICE_NAME
              value: "hold-desk-backend"
            - name: OTEL_RESOURCE_ATTRIBUTES
              value: "service.version=0.1.0,deployment.environment.name=local,org.profile=release,org.owner=platform-foundation,org.repo=release-hold-desk-backend"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          readinessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 2
          resources:
            requests:
              cpu: 50m
              memory: 64Mi
            limits:
              cpu: 250m
              memory: 192Mi
          volumeMounts:
            - name: harness
              mountPath: /opt/harness
              readOnly: true
      volumes:
        - name: harness
          configMap:
            name: hold-desk-otel-harness
---
apiVersion: v1
kind: Service
metadata:
  name: hold-desk-backend-harness
spec:
  selector:
    app.kubernetes.io/name: hold-desk-backend
  ports:
    - name: http
      port: 8080
      targetPort: http
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hold-desk-wrong-endpoint
  labels:
    app.kubernetes.io/name: hold-desk-wrong-endpoint
spec:
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: hold-desk-wrong-endpoint
  template:
    metadata:
      labels:
        app.kubernetes.io/name: hold-desk-wrong-endpoint
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        fsGroup: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: backend
          image: ${NODE_IMAGE}
          args: ["node", "/opt/harness/hold_desk_harness.mjs"]
          ports:
            - name: http
              containerPort: 8080
          env:
            - name: PORT
              value: "8080"
            - name: OTEL_EXPORTER_OTLP_ENDPOINT
              value: "http://127.0.0.1:19999"
            - name: OTEL_SERVICE_NAME
              value: "hold-desk-wrong-endpoint"
            - name: OTEL_RESOURCE_ATTRIBUTES
              value: "service.version=0.1.0,deployment.environment.name=local,org.profile=release,org.owner=platform-foundation,org.repo=release-hold-desk-backend"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          readinessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 2
          resources:
            requests:
              cpu: 50m
              memory: 64Mi
            limits:
              cpu: 250m
              memory: 192Mi
          volumeMounts:
            - name: harness
              mountPath: /opt/harness
              readOnly: true
      volumes:
        - name: harness
          configMap:
            name: hold-desk-otel-harness
---
apiVersion: v1
kind: Service
metadata:
  name: hold-desk-wrong-endpoint
spec:
  selector:
    app.kubernetes.io/name: hold-desk-wrong-endpoint
  ports:
    - name: http
      port: 8080
      targetPort: http
EOF

kubectl -n "$NAMESPACE" rollout status deploy/hold-desk-backend-harness --timeout=3m
kubectl -n "$NAMESPACE" rollout status deploy/hold-desk-wrong-endpoint --timeout=3m

echo "==> Step 3: Port-forward Tempo, Prometheus, Collector, and Backend harnesses"
kubectl -n "$NAMESPACE" port-forward svc/tempo "${TEMPO_PORT}:3200" >/tmp/pf-tempo.log 2>&1 &
PIDS+=($!)
kubectl -n "$NAMESPACE" port-forward svc/prometheus "${PROM_PORT}:9090" >/tmp/pf-prom.log 2>&1 &
PIDS+=($!)
kubectl -n "$NAMESPACE" port-forward svc/otel-collector "${OTEL_HTTP_PORT}:4318" "${OTEL_METRICS_PORT}:8888" >/tmp/pf-otel.log 2>&1 &
PIDS+=($!)
kubectl -n "$NAMESPACE" port-forward svc/hold-desk-backend-harness "${BACKEND_PORT}:8080" >/tmp/pf-backend.log 2>&1 &
PIDS+=($!)
kubectl -n "$NAMESPACE" port-forward svc/hold-desk-wrong-endpoint "${BAD_EP_PORT}:8080" >/tmp/pf-bad-ep.log 2>&1 &
PIDS+=($!)

for port_url in \
  "http://127.0.0.1:${TEMPO_PORT}/ready" \
  "http://127.0.0.1:${PROM_PORT}/-/ready" \
  "http://127.0.0.1:${OTEL_METRICS_PORT}/metrics" \
  "http://127.0.0.1:${BACKEND_PORT}/healthz" \
  "http://127.0.0.1:${BAD_EP_PORT}/healthz"; do
  ready=0
  for _ in $(seq 1 40); do
    if curl -fsS "$port_url" >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 0.5
  done
  test "$ready" -eq 1 || { echo "FAIL: endpoint not ready: $port_url"; exit 1; }
done

echo "==> Step 4 (positive): Drive hold recommendation + approval flow"
curl -fsS -X POST "http://127.0.0.1:${BACKEND_PORT}/api/holds/H-2001/recommend" >/dev/null
curl -fsS -X POST "http://127.0.0.1:${BACKEND_PORT}/api/holds/H-2001/decision" \
  -H "content-type: application/json" \
  -H "x-forwarded-user: casey.lin@example.test" \
  -d '{"decision":"approve","comment":"credit within limit"}' >/dev/null
curl -fsS -X POST "http://127.0.0.1:${BACKEND_PORT}/_flush" >/dev/null

echo "==> Step 5 (positive): Assert backend spans + required attributes arrived in Tempo"
trace_ok=0
for _ in $(seq 1 30); do
  if python3 -I tests/otel/verify_otel_contract.py check-trace \
      --tempo "http://127.0.0.1:${TEMPO_PORT}" \
      --service hold-desk-backend \
      --agent hold-desk-credit 2>/dev/null; then
    trace_ok=1
    break
  fi
  sleep 2
done
test "$trace_ok" -eq 1 || {
  echo "FAIL: hold-desk-backend trace did not satisfy contract in Tempo"
  python3 -I tests/otel/verify_otel_contract.py check-trace \
    --tempo "http://127.0.0.1:${TEMPO_PORT}" \
    --service hold-desk-backend \
    --agent hold-desk-credit || true
  exit 1
}

echo "==> Step 6 (positive): Assert holddesk_* metrics arrived in Prometheus"
metrics_ok=0
for _ in $(seq 1 30); do
  if python3 -I tests/otel/verify_otel_contract.py check-metrics \
      --prometheus "http://127.0.0.1:${PROM_PORT}" 2>/dev/null; then
    metrics_ok=1
    break
  fi
  sleep 2
done
test "$metrics_ok" -eq 1 || {
  echo "FAIL: holddesk_* metrics did not arrive in Prometheus"
  python3 -I tests/otel/verify_otel_contract.py check-metrics \
    --prometheus "http://127.0.0.1:${PROM_PORT}" || true
  exit 1
}

echo "==> Step 7 (negative 1): Span missing required org.* attribute is dropped by collector and fails check"
DROPS_BEFORE="$(python3 -I tests/otel/verify_otel_contract.py collector-drops \
  --collector-metrics "http://127.0.0.1:${OTEL_METRICS_PORT}/metrics")"

NOW_NS="$(python3 -c 'import time; print(int(time.time() * 1e9))')"
END_NS="$(python3 -c 'import time; print(int(time.time() * 1e9) + 5_000_000)')"
curl -fsS -X POST "http://127.0.0.1:${OTEL_HTTP_PORT}/v1/traces" \
  -H "content-type: application/json" \
  -d "{
    \"resourceSpans\": [{
      \"resource\": {
        \"attributes\": [
          {\"key\": \"service.name\", \"value\": {\"stringValue\": \"hold-desk-missing-attr\"}},
          {\"key\": \"service.version\", \"value\": {\"stringValue\": \"0.1.0\"}},
          {\"key\": \"deployment.environment.name\", \"value\": {\"stringValue\": \"local\"}},
          {\"key\": \"org.profile\", \"value\": {\"stringValue\": \"release\"}}
        ]
      },
      \"scopeSpans\": [{
        \"scope\": {\"name\": \"hold-desk\"},
        \"spans\": [{
          \"traceId\": \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",
          \"spanId\": \"bbbbbbbbbbbbbbbb\",
          \"name\": \"invoke_agent hold-desk-credit\",
          \"kind\": 1,
          \"startTimeUnixNano\": \"${NOW_NS}\",
          \"endTimeUnixNano\": \"${END_NS}\",
          \"attributes\": [
            {\"key\": \"gen_ai.operation.name\", \"value\": {\"stringValue\": \"invoke_agent\"}},
            {\"key\": \"gen_ai.agent.name\", \"value\": {\"stringValue\": \"hold-desk-credit\"}}
          ]
        }]
      }]
    }]
  }" >/dev/null

sleep 6
DROPS_AFTER="$(python3 -I tests/otel/verify_otel_contract.py collector-drops \
  --collector-metrics "http://127.0.0.1:${OTEL_METRICS_PORT}/metrics")"
echo "collector filter drops: before=${DROPS_BEFORE} after=${DROPS_AFTER}"
test "$DROPS_AFTER" -gt "$DROPS_BEFORE" || {
  echo "FAIL: collector did not drop span missing required org.owner/org.repo attributes"
  exit 1
}

if python3 -I tests/otel/verify_otel_contract.py check-trace \
    --tempo "http://127.0.0.1:${TEMPO_PORT}" \
    --service hold-desk-missing-attr \
    --agent hold-desk-credit >/dev/null 2>&1; then
  echo "FAIL: non-compliant span should have been dropped and failed verification"
  exit 1
fi
echo "ok   negative 1: span missing required attribute was dropped by collector and failed check"

echo "==> Step 8 (negative 2): Service exporting to wrong OTLP endpoint fails check"
curl -fsS -X POST "http://127.0.0.1:${BAD_EP_PORT}/api/holds/H-2001/recommend" >/dev/null
FLUSH_JSON="$(curl -fsS -X POST "http://127.0.0.1:${BAD_EP_PORT}/_flush")"
echo "wrong-endpoint flush result: ${FLUSH_JSON}"
python3 -c '
import json, sys
data = json.loads(sys.argv[1])
assert data["exportErrors"] >= 1, data
' "$FLUSH_JSON"

sleep 6
if python3 -I tests/otel/verify_otel_contract.py check-trace \
    --tempo "http://127.0.0.1:${TEMPO_PORT}" \
    --service hold-desk-wrong-endpoint \
    --agent hold-desk-credit >/dev/null 2>&1; then
  echo "FAIL: service with wrong OTLP endpoint should not have traces in Tempo"
  exit 1
fi
echo "ok   negative 2: wrong OTLP endpoint detected (export error + missing Tempo trace)"

echo "otel-kind-check: ok"
