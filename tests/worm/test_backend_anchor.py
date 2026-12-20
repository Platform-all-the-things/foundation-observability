import copy
import json
import sys
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools" / "worm-audit-exporter"
sys.path.insert(0, str(TOOLS_DIR))
import exporter  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"
ENTRIES = json.loads((FIX / "backend-audit-entries.json").read_text(encoding="utf-8"))
HEAD = (FIX / "backend-audit-head.txt").read_text().strip()


class BackendChain(unittest.TestCase):
    def test_chain_written_by_the_backend_verifies_here(self):
        # The fixture was produced by the backend's own auditchain.mjs (incl. non-ASCII and nested values): this proves the two canonical forms agree.
        r = exporter.verify_backend_chain(ENTRIES)
        self.assertEqual(r, {"ok": True, "length": 4, "head": HEAD})

    def test_edit_is_detected(self):
        e = copy.deepcopy(ENTRIES); e[1]["by"] = "mallory"
        with self.assertRaisesRegex(ValueError, "entry 1.*edited"):
            exporter.verify_backend_chain(e)

    def test_removal_insertion_reorder_are_detected(self):
        for e in ([ENTRIES[0], ENTRIES[2], ENTRIES[3]], [ENTRIES[0], ENTRIES[1], ENTRIES[1], ENTRIES[2]], [ENTRIES[1], ENTRIES[0], ENTRIES[2]]):
            with self.assertRaises(ValueError):
                exporter.verify_backend_chain(e)

    def test_anchor_proves_truncation_and_rewriting(self):
        self.assertTrue(exporter.verify_backend_chain(ENTRIES, anchor=HEAD)["ok"])
        with self.assertRaisesRegex(ValueError, "anchored head"):
            exporter.verify_backend_chain(ENTRIES[:3], anchor=HEAD)
        with self.assertRaisesRegex(ValueError, "anchored head"):
            exporter.verify_backend_chain(ENTRIES, anchor="f" * 64)

    def test_anchor_record_is_a_chained_worm_record_carrying_the_head(self):
        rec = exporter.build_anchor_record(HEAD, 4, at="2026-12-20T10:00:00Z")
        self.assertEqual(rec["payload_sha256"], HEAD); self.assertEqual(rec["event"], "backend_audit_anchor")
        self.assertEqual(rec["prev_hash"], exporter.GENESIS_HASH)
        exporter.verify_chain([rec])

    def test_anchor_refuses_bad_input(self):
        for bad in ("short", "G" * 64, ""):
            with self.assertRaises(ValueError):
                exporter.build_anchor_record(bad, 4)
        with self.assertRaises(ValueError):
            exporter.build_anchor_record(HEAD, 0)


if __name__ == "__main__":
    unittest.main()
