# Model Gateway (LLM) Alert Runbooks

## LiteLLMFailureRatioHigh

- **Severity / Category:** `warning` / `engineering`
- **Signal:** More than 5% of LiteLLM proxy requests failed over 10 minutes.
- **Triage:**
  1. Check LiteLLM logs for upstream provider HTTP 429/5xx errors or invalid model routes.
  2. Confirm virtual key budgets and rate limits are not exhausted.
- **Remediation:** Switch `ModelRoute` to a healthy fallback or resolve upstream quota/provider issues.

## LiteLLMLatencyHigh

- **Severity / Category:** `warning` / `engineering`
- **Signal:** p95 LiteLLM request latency exceeded 10 seconds for 10 minutes.
- **Triage:**
  1. Inspect Tempo traces for slow `gen_ai` spans and compare prompt token sizes.
  2. Check upstream model provider status and LiteLLM connection pool saturation.
- **Remediation:** Reduce prompt payload size, switch to a lower-latency model route, or scale LiteLLM replicas.

## LiteLLMDeploymentDegraded

- **Severity / Category:** `warning` / `engineering`
- **Signal:** `litellm_deployment_state >= 1` for a model deployment for 5 minutes.
- **Triage:**
  1. Identify `{{ $labels.litellm_model_name }}` and check LiteLLM health endpoints.
  2. Verify network egress policy permits traffic to the configured model endpoint.
- **Remediation:** Fail over to the secondary model deployment or restore egress connectivity.

## LiteLLMKeyBudgetExhausted

- **Severity / Category:** `warning` / `security`
- **Signal:** Remaining budget for API key `{{ $labels.api_key_alias }}` is at or below zero.
- **Triage:**
  1. Check FinOps spend dashboards to determine whether traffic was legitimate or a runaway agent loop.
  2. Review agent call budgets in `release-platform-registry` skills.
- **Remediation:** Fix any runaway loop first; only raise or reset the virtual key spend cap after owner sign-off.

## LiteLLMSpendSpike

- **Severity / Category:** `warning` / `engineering`
- **Signal:** Hourly model spend exceeds 3x the same hour yesterday for 15 minutes.
- **Triage:**
  1. Break down spend by virtual key, agent, and model on the FinOps dashboard.
  2. Check for retry storms or inflated prompt context sizes.
- **Remediation:** Engage Tier 2 kill switch if spend is anomalous and unapproved; adjust call budgets before resuming.

## ModelGatewayAvailability

- **Severity / Category:** `critical` (page) / `warning` (ticket) / `engineering`
- **Signal:** Model gateway error budget burn rate exceeds the 99% 7-day SLO.
- **Triage:**
  1. Correlate with `LiteLLMFailureRatioHigh` and `LiteLLMDeploymentDegraded`.
  2. Inspect LiteLLM pod readiness and upstream provider errors.
- **Remediation:** Reroute traffic to a healthy model deployment or roll back recent gateway config changes.
