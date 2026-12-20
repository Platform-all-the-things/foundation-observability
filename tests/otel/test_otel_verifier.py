import importlib.util
import pathlib
import unittest

_SPEC = importlib.util.spec_from_file_location(
    "verify_otel_contract",
    pathlib.Path(__file__).resolve().parent / "verify_otel_contract.py",
)
_MOD = importlib.util.module_from_spec(_SPEC)
assert _SPEC and _SPEC.loader
_SPEC.loader.exec_module(_MOD)

parse_filter_drops = _MOD.parse_filter_drops
validate_holddesk_metrics = _MOD.validate_holddesk_metrics
validate_trace = _MOD.validate_trace


def _valid_trace(drop_attr: str | None = None, service_name: str = "hold-desk-backend") -> dict:
    res_attrs = [
        {"key": "service.name", "value": {"stringValue": service_name}},
        {"key": "service.version", "value": {"stringValue": "0.1.0"}},
        {"key": "deployment.environment.name", "value": {"stringValue": "local"}},
        {"key": "org.profile", "value": {"stringValue": "release"}},
        {"key": "org.owner", "value": {"stringValue": "platform-foundation"}},
        {"key": "org.repo", "value": {"stringValue": "release-hold-desk-backend"}},
    ]
    if drop_attr:
        res_attrs = [a for a in res_attrs if a["key"] != drop_attr]

    spans = [
        {
            "name": "invoke_agent hold-desk-credit",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
                {"key": "gen_ai.agent.name", "value": {"stringValue": "hold-desk-credit"}},
                {"key": "holddesk.stage", "value": {"stringValue": "credit"}},
            ],
        },
        {
            "name": "execute_tool get_hold",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "get_hold"}},
                {"key": "gen_ai.agent.name", "value": {"stringValue": "hold-desk-credit"}},
            ],
        },
        {
            "name": "execute_tool get_customer_credit",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "get_customer_credit"}},
                {"key": "gen_ai.agent.name", "value": {"stringValue": "hold-desk-credit"}},
            ],
        },
        {
            "name": "execute_tool get_order",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "get_order"}},
                {"key": "gen_ai.agent.name", "value": {"stringValue": "hold-desk-credit"}},
            ],
        },
    ]
    return {
        "batches": [
            {
                "resource": {"attributes": res_attrs},
                "scopeSpans": [{"spans": spans}],
            }
        ]
    }


def _valid_metrics() -> dict:
    return {
        "holddesk_recommendations_total": [{"metric": {"stage": "credit"}, "value": [1, "1"]}],
        "holddesk_approval_decisions_total": [{"metric": {"decision": "approved"}, "value": [1, "1"]}],
        "holddesk_pending_approvals": [{"metric": {}, "value": [1, "0"]}],
        "holddesk_approval_wait_seconds_count": [{"metric": {}, "value": [1, "1"]}],
        "holddesk_unapproved_release_attempts_total": [{"metric": {}, "value": [1, "0"]}],
    }


class TestOtelContractVerifier(unittest.TestCase):
    def test_valid_trace_passes(self) -> None:
        self.assertEqual(validate_trace(_valid_trace()), [])

    def test_negative_missing_org_owner_fails(self) -> None:
        errs = validate_trace(_valid_trace(drop_attr="org.owner"))
        self.assertTrue(any("org.owner" in e for e in errs), errs)

    def test_negative_missing_service_version_fails(self) -> None:
        errs = validate_trace(_valid_trace(drop_attr="service.version"))
        self.assertTrue(any("service.version" in e for e in errs), errs)

    def test_negative_empty_trace_fails(self) -> None:
        errs = validate_trace({"batches": []})
        self.assertTrue(errs)

    def test_negative_wrong_service_fails(self) -> None:
        errs = validate_trace(_valid_trace(service_name="other-service"))
        self.assertTrue(any("hold-desk-backend" in e for e in errs), errs)

    def test_valid_metrics_pass(self) -> None:
        self.assertEqual(validate_holddesk_metrics(_valid_metrics()), [])

    def test_negative_unapproved_release_attempt_fails(self) -> None:
        m = _valid_metrics()
        m["holddesk_unapproved_release_attempts_total"] = [{"metric": {}, "value": [1, "1"]}]
        errs = validate_holddesk_metrics(m)
        self.assertTrue(any("unapproved_release_attempts_total" in e for e in errs), errs)

    def test_negative_missing_recommendations_metric_fails(self) -> None:
        m = _valid_metrics()
        m["holddesk_recommendations_total"] = []
        errs = validate_holddesk_metrics(m)
        self.assertTrue(any("holddesk_recommendations_total" in e for e in errs), errs)

    def test_parse_filter_drops(self) -> None:
        sample = (
            "# HELP otelcol_processor_filter_spans_filtered Number of spans dropped\n"
            'otelcol_processor_filter_spans_filtered{processor="filter/required-attributes"} 3\n'
        )
        self.assertEqual(parse_filter_drops(sample), 3.0)


if __name__ == "__main__":
    unittest.main()
