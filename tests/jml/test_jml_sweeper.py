"""Unit tests for charts/jml-sweeper/files/sweeper.py (A6 / S1.4)."""

from __future__ import annotations

import copy
import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SWEEPER_DIR = REPO_ROOT / "charts" / "jml-sweeper" / "files"
sys.path.insert(0, str(SWEEPER_DIR))

import sweeper  # noqa: E402


FIXED_NOW = dt.datetime(2026, 12, 20, 12, 0, 0, tzinfo=dt.timezone.utc)


def _sample_inventory() -> dict:
    return {
        "owners": [
            {"id": "team-credit-ops", "status": "active"},
            {"id": "team-pricing-ops", "status": "active"},
            {"id": "team-former-pilot", "status": "departed"},
        ],
        "agents": [
            {"id": "agent-credit-rev", "owner": "team-credit-ops", "status": "active"},
            {"id": "agent-legacy-ops", "owner": "team-former-pilot", "status": "retired"},
        ],
        "tool_grants": [
            {
                "id": "grant-credit-read",
                "agent": "agent-credit-rev",
                "owner": "team-credit-ops",
                "tool": "get_customer_credit",
                "status": "active",
            },
            {
                "id": "grant-orphan-owner",
                "agent": "agent-credit-rev",
                "owner": "team-former-pilot",
                "tool": "list_open_holds",
                "status": "active",
            },
            {
                "id": "grant-retired-agent",
                "agent": "agent-legacy-ops",
                "owner": "team-pricing-ops",
                "tool": "add_hold_note",
                "status": "active",
            },
        ],
        "virtual_keys": [
            {
                "id": "vk-credit-active",
                "owner": "team-credit-ops",
                "expires_at": "2030-01-01T00:00:00Z",
                "status": "active",
            },
            {
                "id": "vk-expired-demo",
                "owner": "team-pricing-ops",
                "expires_at": "2024-01-01T00:00:00Z",
                "status": "active",
            },
            {
                "id": "vk-ownerless",
                "owner": "",
                "expires_at": "2030-01-01T00:00:00Z",
                "status": "active",
            },
        ],
    }


class TestJmlSweeper(unittest.TestCase):
    def test_dry_run_default_reports_all_findings_without_mutating(self) -> None:
        inv = _sample_inventory()
        original = copy.deepcopy(inv)
        report, updated = sweeper.sweep_inventory(inv, revoke=False, now=FIXED_NOW)

        self.assertEqual(report["mode"], "dry_run")
        self.assertEqual(report["revoked_count"], 0)
        self.assertEqual(report["findings_count"], 5)
        self.assertEqual(updated, original)

        kinds = {f["kind"] for f in report["findings"]}
        self.assertEqual(
            kinds,
            {
                "retired_agent_identity",
                "orphaned_tool_grant",
                "expired_virtual_key",
                "ownerless_virtual_key",
            },
        )
        self.assertTrue(all(not f["revoked"] for f in report["findings"]))

    def test_revoke_flag_revokes_only_stale_and_never_touches_owned(self) -> None:
        inv = _sample_inventory()
        report, updated = sweeper.sweep_inventory(inv, revoke=True, now=FIXED_NOW)

        self.assertEqual(report["mode"], "revoke")
        self.assertEqual(report["findings_count"], 5)
        self.assertEqual(report["revoked_count"], 5)

        agents = {a["id"]: a for a in updated["agents"]}
        grants = {g["id"]: g for g in updated["tool_grants"]}
        keys = {k["id"]: k for k in updated["virtual_keys"]}

        # Revoked items
        self.assertEqual(agents["agent-legacy-ops"]["status"], "revoked")
        self.assertEqual(grants["grant-orphan-owner"]["status"], "revoked")
        self.assertEqual(grants["grant-retired-agent"]["status"], "revoked")
        self.assertEqual(keys["vk-expired-demo"]["status"], "revoked")
        self.assertEqual(keys["vk-ownerless"]["status"], "revoked")

        # Negative invariant: still-owned active items are NEVER touched
        self.assertEqual(agents["agent-credit-rev"]["status"], "active")
        self.assertNotIn("revoked_at", agents["agent-credit-rev"])
        self.assertEqual(grants["grant-credit-read"]["status"], "active")
        self.assertNotIn("revoked_at", grants["grant-credit-read"])
        self.assertEqual(keys["vk-credit-active"]["status"], "active")
        self.assertNotIn("revoked_at", keys["vk-credit-active"])

    def test_clean_inventory_produces_zero_findings(self) -> None:
        clean = {
            "owners": [{"id": "team-credit-ops", "status": "active"}],
            "agents": [{"id": "agent-credit-rev", "owner": "team-credit-ops", "status": "active"}],
            "tool_grants": [
                {
                    "id": "grant-credit-read",
                    "agent": "agent-credit-rev",
                    "owner": "team-credit-ops",
                    "tool": "get_customer_credit",
                    "status": "active",
                }
            ],
            "virtual_keys": [
                {
                    "id": "vk-credit-active",
                    "owner": "team-credit-ops",
                    "expires_at": "2030-01-01T00:00:00Z",
                    "status": "active",
                }
            ],
        }
        report, updated = sweeper.sweep_inventory(clean, revoke=True, now=FIXED_NOW)
        self.assertEqual(report["findings_count"], 0)
        self.assertEqual(report["revoked_count"], 0)
        self.assertEqual(updated, clean)

    def test_cli_refuses_in_place_without_revoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inv_path = Path(tmp) / "inv.json"
            inv_path.write_text(json.dumps(_sample_inventory()), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SWEEPER_DIR / "sweeper.py"), "--inventory", str(inv_path), "--in-place"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("--revoke", proc.stderr)


if __name__ == "__main__":
    unittest.main()
