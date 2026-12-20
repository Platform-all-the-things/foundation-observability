# Alert Runbooks

Every Prometheus alert rule in `charts/prometheus/rules/*.yaml` links to a section in one of these runbooks via `annotations.runbook_url`.

## Routing Policy

Alertmanager (`charts/alertmanager/templates/configmap.yaml`) routes alerts by `category` and `severity`:

| Matcher | Receiver | Repeat Interval |
|---|---|---|
| `category="security"`, `severity="critical"` | `security-page` | `30m` |
| `category="security"` | `security-ticket` | `2h` |
| `severity="critical"` | `platform-page` | `1h` |
| `severity="warning"` | `platform-ticket` | `4h` |
| fallback | `platform-default` | `4h` (`2h` in production) |

## Runbook Index

- [Security alerts](security.md)
- [Telemetry platform alerts](platform.md)
- [Model gateway (LLM) alerts](llm.md)
- [Agent runtime alerts](agents.md)
- [Delivery and governance alerts](delivery.md)
