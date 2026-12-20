# Agent Runtime Alert Runbooks

## AgentRunSuccess

- **Severity / Category:** `critical` (page) / `warning` (ticket) / `engineering`
- **Signal:** `invoke_agent` spans with `STATUS_CODE_ERROR` are burning the 95% 7-day SLO too quickly.
- **Triage:**
  1. Filter Tempo traces by `gen_ai.operation.name="invoke_agent"` and `status=error`.
  2. Check whether failures originate in skill loading, MCP tool denials, or model gateway timeouts.
- **Remediation:** Fix the failing dependency (MCP server, skill manifest, or model route) and verify eval tests pass.

## AgentRunLatency

- **Severity / Category:** `warning` / `engineering`
- **Signal:** `invoke_agent` runs slower than 8.192 s are burning the 90% 7-day latency SLO.
- **Triage:**
  1. Inspect slow agent traces in Tempo to separate LLM inference latency from ERP/MCP tool latency.
  2. Verify tool call counts per run have not spiked near skill call budgets.
- **Remediation:** Optimize slow tool queries or model route latency and validate against the k6 latency budget.
