"""Unit and negative tests for Grafana dashboard generation and provisioning config."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

import verify_grafana_provisioning as verifier  # noqa: E402


class DashboardProvisioningTests(unittest.TestCase):
    dashboards_dir = os.path.join(REPO_ROOT, "charts", "grafana", "dashboards")
    build_script = os.path.join(REPO_ROOT, "dashboards", "src", "build.py")
    provisioning_tpl = os.path.join(
        REPO_ROOT, "charts", "grafana", "templates", "configmap-provisioning.yaml"
    )

    def test_committed_dashboards_match_generator_without_drift(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            res = subprocess.run(
                [sys.executable, "-I", self.build_script, tmpdir],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)

            generated = sorted(f for f in os.listdir(tmpdir) if f.endswith(".json"))
            committed = sorted(f for f in os.listdir(self.dashboards_dir) if f.endswith(".json"))
            self.assertEqual(len(committed), 11)
            self.assertEqual(committed, generated)

            for name in committed:
                with open(os.path.join(self.dashboards_dir, name), encoding="utf-8") as fh:
                    committed_text = fh.read()
                with open(os.path.join(tmpdir, name), encoding="utf-8") as fh:
                    generated_text = fh.read()
                self.assertEqual(
                    committed_text,
                    generated_text,
                    msg=f"{name} drifted from dashboards/src/build.py; re-run build.py",
                )

    def test_all_ten_dashboards_pass_schema_and_datasource_validation(self):
        dashboards = verifier.validate_dashboard_dir(self.dashboards_dir, expected_count=11)
        self.assertEqual(len(dashboards), 11)
        self.assertIn("sec-approvals-policy", dashboards)
        self.assertIn("eng-service-health", dashboards)

    def test_provisioning_template_locks_dashboards_and_declares_datasources(self):
        with open(self.provisioning_tpl, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("disableDeletion: true", text)
        self.assertIn("allowUiUpdates: false", text)
        for uid in ("uid: prometheus", "uid: tempo", "uid: loki"):
            self.assertIn(uid, text)

    def test_negative_rejects_malformed_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "broken.json"), "w", encoding="utf-8") as fh:
                fh.write('{"uid": "broken",')
            with self.assertRaisesRegex(ValueError, "invalid JSON"):
                verifier.validate_dashboard_dir(tmpdir)

    def test_negative_rejects_filename_uid_mismatch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            payload = {"uid": "actual-uid", "title": "Test", "schemaVersion": 39, "panels": [{"type": "stat"}]}
            with open(os.path.join(tmpdir, "wrong-name.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            with self.assertRaisesRegex(ValueError, "filename does not match uid"):
                verifier.validate_dashboard_dir(tmpdir)

    def test_negative_rejects_unknown_datasource(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            payload = {
                "uid": "bad-ds",
                "title": "Bad Datasource",
                "schemaVersion": 39,
                "panels": [
                    {
                        "type": "timeseries",
                        "datasource": {"uid": "rogue-datasource"},
                        "targets": [{"expr": "up"}],
                    }
                ],
            }
            with open(os.path.join(tmpdir, "bad-ds.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            with self.assertRaisesRegex(ValueError, "unknown datasource"):
                verifier.validate_dashboard_dir(tmpdir)

    def test_negative_rejects_empty_panels_or_missing_uid(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            payload = {"uid": "empty-panels", "title": "Empty", "schemaVersion": 39, "panels": []}
            with open(os.path.join(tmpdir, "empty-panels.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            with self.assertRaisesRegex(ValueError, "non-empty list"):
                verifier.validate_dashboard_dir(tmpdir)


if __name__ == "__main__":
    unittest.main()
