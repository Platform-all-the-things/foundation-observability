import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

import check_alertmanager_and_runbooks as checker  # noqa: E402


class AlertmanagerAndRunbooksTest(unittest.TestCase):
    def test_committed_rules_link_to_valid_runbook_sections(self):
        rules_dir = os.path.join(REPO_ROOT, "charts", "prometheus", "rules")
        runbooks_dir = os.path.join(REPO_ROOT, "docs", "runbooks")
        problems, count = checker.validate_rules_and_runbooks(rules_dir, runbooks_dir)
        self.assertEqual(problems, [], f"unexpected rule/runbook issues: {problems}")
        self.assertGreaterEqual(count, 20)

    def test_negative_rule_without_runbook_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules_dir = os.path.join(tmp, "rules")
            os.makedirs(rules_dir)
            bad_rule = {
                "groups": [
                    {
                        "name": "negative-test",
                        "rules": [
                            {
                                "alert": "OrphanAlertWithoutRunbook",
                                "expr": "up == 0",
                                "labels": {"severity": "warning", "category": "engineering"},
                                "annotations": {"summary": "Missing runbook_url"},
                            }
                        ],
                    }
                ]
            }
            with open(os.path.join(rules_dir, "bad.yaml"), "w", encoding="utf-8") as fh:
                yaml.safe_dump(bad_rule, fh)

            runbooks_dir = os.path.join(REPO_ROOT, "docs", "runbooks")
            problems, _ = checker.validate_rules_and_runbooks(rules_dir, runbooks_dir)
            self.assertTrue(
                any("OrphanAlertWithoutRunbook" in p and "missing annotations.runbook_url" in p for p in problems),
                f"expected missing runbook error, got: {problems}",
            )

    def test_negative_rule_with_broken_anchor_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules_dir = os.path.join(tmp, "rules")
            os.makedirs(rules_dir)
            bad_rule = {
                "groups": [
                    {
                        "name": "negative-anchor",
                        "rules": [
                            {
                                "alert": "BrokenAnchorAlert",
                                "expr": "up == 0",
                                "labels": {"severity": "critical", "category": "security"},
                                "annotations": {
                                    "summary": "Broken anchor",
                                    "runbook_url": checker.RUNBOOK_URL_PREFIX + "security.md#doesnotexist",
                                },
                            }
                        ],
                    }
                ]
            }
            with open(os.path.join(rules_dir, "broken.yaml"), "w", encoding="utf-8") as fh:
                yaml.safe_dump(bad_rule, fh)

            runbooks_dir = os.path.join(REPO_ROOT, "docs", "runbooks")
            problems, _ = checker.validate_rules_and_runbooks(rules_dir, runbooks_dir)
            self.assertTrue(
                any("BrokenAnchorAlert" in p and "not found" in p for p in problems),
                f"expected broken anchor error, got: {problems}",
            )

    def test_negative_alertmanager_undefined_receiver_is_refused(self):
        bad_cfg = {
            "route": {
                "receiver": "platform-default",
                "routes": [
                    {"matchers": ['category="security"'], "receiver": "ghost-receiver"},
                ],
            },
            "inhibit_rules": [{"source_matchers": ['severity="critical"'], "target_matchers": ['severity="warning"']}],
            "receivers": [
                {"name": "platform-default"},
                {"name": "security-page"},
                {"name": "security-ticket"},
                {"name": "platform-page"},
                {"name": "platform-ticket"},
            ],
        }
        problems = checker.validate_alertmanager_config(bad_cfg)
        self.assertTrue(
            any("ghost-receiver" in p for p in problems),
            f"expected undefined receiver error, got: {problems}",
        )

    def test_alertmanager_chart_renders_valid_config_across_environments(self):
        helm_bin = shutil.which("helm")
        if not helm_bin:
            self.skipTest("helm not installed in PATH")

        chart_dir = os.path.join(REPO_ROOT, "charts", "alertmanager")
        subprocess.run([helm_bin, "dependency", "build", chart_dir], check=True, stdout=subprocess.DEVNULL)

        for env in ("local", "staging", "production"):
            rendered = subprocess.check_output(
                [
                    helm_bin,
                    "template",
                    "alertmanager",
                    chart_dir,
                    "-n",
                    "foundation-observability",
                    "-f",
                    os.path.join(REPO_ROOT, "adapters", "local", "values.yaml"),
                    "-f",
                    os.path.join(chart_dir, f"values-{env}.yaml"),
                ],
                text=True,
            )
            docs = [d for d in yaml.safe_load_all(rendered) if d]
            cfg_maps = [d for d in docs if d.get("kind") == "ConfigMap"]
            self.assertEqual(len(cfg_maps), 1, f"{env}: expected 1 ConfigMap")
            am_yaml = cfg_maps[0]["data"]["alertmanager.yml"]
            cfg = yaml.safe_load(am_yaml)
            problems = checker.validate_alertmanager_config(cfg)
            self.assertEqual(problems, [], f"{env}: invalid alertmanager config: {problems}")


if __name__ == "__main__":
    unittest.main()
