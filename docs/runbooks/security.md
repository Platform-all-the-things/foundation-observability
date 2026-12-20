# Security Alert Runbooks

## GatewayDenySpike

- **Severity / Category:** `warning` / `security`
- **Signal:** More than 25% of `agentgateway` `tools/call` spans fail with `Authorization` or `MCP` errors for 10m.
- **Triage:**
  1. Open the Security / Tool grants dashboard in Grafana and filter by `gen_ai.agent.name` and `gen_ai.tool.name`.
  2. Check recent changes to `skill.yaml` or ToolGrant manifests in `release-platform-registry`.
  3. Inspect `agentgateway` logs in Loki for repeated denials from a single SPIFFE `jwt_sub`.
- **Remediation:** If an agent is probing ungranted tools, engage the Tier 1 kill switch and revoke its write grant before rotating credentials. If a legitimate rollout missed a grant, update the manifest via PR.

## ToolCallWithoutIdentity

- **Severity / Category:** `critical` / `security`
- **Signal:** `agentgateway` served a tool call with empty `jwt_sub` and no error.
- **Triage:**
  1. Immediately engage the Tier 2 kill switch (`PUT /api/admin/killswitch`) to halt agent recommendations.
  2. Query Tempo for traces on `agentgateway` with `mcp.method.name="tools/call"` and missing `jwt.sub`.
  3. Inspect `agentgateway` JWT/SPIFFE authentication policy and recent Helm values changes.
- **Remediation:** Restore strict JWT enforcement on `agentgateway`, verify negative identity tests pass, and record an incident audit entry with the affected `correlation_id` values.

## GatewayJwtRejections

- **Severity / Category:** `warning` / `security`
- **Signal:** More than 5 `JwtAuth` rejections on `agentgateway` in 10 minutes.
- **Triage:**
  1. Check SPIRE agent and server health (`kubectl -n foundation-cluster get pods`).
  2. Verify token clock skew and JWKS endpoint reachability from `agentgateway`.
- **Remediation:** Restart unhealthy SPIRE workload attestors or fix expired issuer trust bundles via GitOps PR.

## UnapprovedHoldRelease

- **Severity / Category:** `critical` / `security`
- **Signal:** `holddesk_unapproved_release_attempts_total` increased in the last 5 minutes.
- **Triage:**
  1. Engage Tier 1 kill switch immediately to block all write-tool releases.
  2. Query Loki audit logs by `correlation_id` to identify the caller principal, role, and target hold ID.
  3. Verify `release-erp-mock` / ERP hold status was not mutated without a matching human approval record.
- **Remediation:** Treat as a policy breach. Keep Tier 1 engaged until root cause is fixed and verified by security tests.

## ApprovalBacklog

- **Severity / Category:** `warning` / `security`
- **Signal:** More than 20 Hold Desk recommendations waiting for approval for over 30 minutes.
- **Triage:**
  1. Confirm Hold Desk frontend and backend health probes are green.
  2. Check whether Tier 1 kill switch is engaged or approver notifications are delayed.
- **Remediation:** Notify the on-duty approver group and verify no backend/UI incident is blocking approval submission.

## GatewayDown

- **Severity / Category:** `critical` / `security`
- **Signal:** No `agentgateway` target is up for 5 minutes.
- **Triage:**
  1. Inspect `agentgateway` pods and events (`kubectl describe pod -l app.kubernetes.io/name=agentgateway`).
  2. Check recent ConfigMap or image digest updates.
- **Remediation:** Roll back the broken release or restore pod scheduling capacity; confirm `up{job="agentgateway"} > 0`.

## AgentGatewayAvailability

- **Severity / Category:** `critical` (page) / `warning` (ticket) / `security`
- **Signal:** `agentgateway` 5xx error budget burn rate exceeds the 99.5% 7-day SLO.
- **Triage:**
  1. Inspect `agentgateway` error logs and Tempo error traces for upstream MCP server timeouts or crashes.
  2. Check whether `GatewayDown` is also firing (which inhibits lower-level noise).
- **Remediation:** Stabilize failing upstream MCP pods or roll back recent gateway route policy changes.
