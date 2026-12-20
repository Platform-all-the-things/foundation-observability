# Delivery and Governance Alert Runbooks

## DeliveryExporterStale

- **Severity / Category:** `warning` / `security`
- **Signal:** `delivery-exporter` has not completed a successful GitHub scrape for 30 minutes.
- **Triage:**
  1. Check `delivery-exporter` pod logs for GitHub API rate-limit or token authentication errors.
  2. Verify the exporter Secret mount and outbound HTTPS connectivity to `api.github.com`.
- **Remediation:** Rotate the expired token or wait for rate-limit reset; confirm `delivery_exporter_last_success_timestamp_seconds` advances.

## DeliveryExporterMissing

- **Severity / Category:** `warning` / `security`
- **Signal:** `delivery_exporter_last_success_timestamp_seconds` is absent for 15 minutes.
- **Triage:**
  1. Check `delivery-exporter` Deployment replicas and pod readiness in `foundation-observability`.
  2. Verify Prometheus is scraping the `delivery-exporter` service.
- **Remediation:** Restore the `delivery-exporter` Deployment and verify its `/metrics` endpoint returns 200.

## MergeWithoutApproval

- **Severity / Category:** `warning` / `security`
- **Signal:** A pull request was merged in `{{ $labels.repo }}` without an approving review.
- **Triage:**
  1. Inspect the merged PR and GitHub audit log for ruleset bypasses or misconfigured branch protection.
  2. Verify the repository's profile mapping in `governance-org`.
- **Remediation:** Re-enable ruleset enforcement for the affected repository and review the merged diff for unauthorized changes.

## RepositoryOutsideGrammar

- **Severity / Category:** `warning` / `security`
- **Signal:** One or more repositories do not match `<profile>-<subject>`, leaving them ungoverned.
- **Triage:**
  1. Query `control_repos{managed="false"}` in Prometheus to list offending repository names.
  2. Confirm whether the repository is a new project that needs renaming or archiving.
- **Remediation:** Rename the repository to match an approved profile prefix or archive it via org governance review.

## ProductionChangeFailureHigh

- **Severity / Category:** `warning` / `engineering`
- **Signal:** More than 30% of production deployments failed over the last 24 hours.
- **Triage:**
  1. Review failed promotion and deployment workflow runs in GitHub Actions.
  2. Check whether a shared chart, admission policy, or staging gate regression is causing repeated rollbacks.
- **Remediation:** Pause non-urgent promotions, fix the root cause in staging, and verify green CI before resuming production releases.
