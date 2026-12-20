import copy
import hashlib
import http.server
import json
import sys
import tempfile
import threading
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools" / "worm-audit-exporter"
sys.path.insert(0, str(TOOLS_DIR))
import exporter  # noqa: E402
import siem_sink  # noqa: E402


class InMemoryWormS3Server:
    """In-process S3 Object Lock mock enforcing COMPLIANCE retention for unit tests."""

    def __init__(self) -> None:
        self.buckets: dict[str, bool] = {}
        self.objects: dict[tuple[str, str, str], dict] = {}
        self._ver = 0
        self._server = self._build_server()
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def _build_server(self) -> http.server.ThreadingHTTPServer:
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_PUT(self):  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""

                if len(parts) == 1:
                    bucket = parts[0]
                    locked = self.headers.get("x-amz-bucket-object-lock-enabled", "").lower() == "true"
                    parent.buckets[bucket] = locked
                    self.send_response(200)
                    self.end_headers()
                    return

                bucket, key = parts[0], "/".join(parts[1:])
                if bucket not in parent.buckets:
                    self.send_response(404)
                    self.end_headers()
                    return
                parent._ver += 1
                ver = f"v{parent._ver}"
                parent.objects[(bucket, key, ver)] = {
                    "body": body,
                    "mode": self.headers.get("x-amz-object-lock-mode", ""),
                    "retain_until": self.headers.get("x-amz-object-lock-retain-until-date", ""),
                }
                self.send_response(200)
                self.send_header("x-amz-version-id", ver)
                self.end_headers()

            def do_GET(self):  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                qs = urllib.parse.parse_qs(parsed.query)
                bucket, key = parts[0], "/".join(parts[1:])
                ver = qs.get("versionId", [""])[0]
                rec = parent.objects.get((bucket, key, ver))
                if not rec:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(rec["body"])

            def do_DELETE(self):  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                qs = urllib.parse.parse_qs(parsed.query)
                bucket, key = parts[0], "/".join(parts[1:])
                ver = qs.get("versionId", [""])[0]
                rec = parent.objects.get((bucket, key, ver))
                if not rec:
                    self.send_response(404)
                    self.end_headers()
                    return
                if rec["mode"] == "COMPLIANCE" and rec["retain_until"]:
                    until = datetime.strptime(rec["retain_until"], "%Y-%m-%dT%H:%M:%SZ").replace(
                        tzinfo=timezone.utc
                    )
                    if until > datetime.now(timezone.utc):
                        self.send_response(403)
                        self.end_headers()
                        self.wfile.write(b"<Error><Code>AccessDenied</Code><Message>Object is WORM protected</Message></Error>")
                        return
                del parent.objects[(bucket, key, ver)]
                self.send_response(204)
                self.end_headers()

        return http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class WormExporterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.s3 = InMemoryWormS3Server()
        self.tmp = tempfile.TemporaryDirectory()
        self.siem_log = Path(self.tmp.name) / "siem.log"
        self.sink_srv, _ = siem_sink.start_siem_sink("127.0.0.1", 0, self.siem_log)
        self.sink_port = self.sink_srv.server_address[1]
        self.client = exporter.S3WormClient(
            endpoint=f"http://127.0.0.1:{self.s3.port}",
            access_key="auditadmin",
            secret_key="auditlocalpass",
        )

    def tearDown(self) -> None:
        self.sink_srv.shutdown()
        self.sink_srv.server_close()
        self.s3.close()
        self.tmp.cleanup()

    def _sample_events(self) -> list[dict]:
        return [
            {
                "correlation_id": "corr-100",
                "event": "hold.recommended",
                "actor": "hold-desk-credit",
                "payload_sha256": hashlib.sha256(b"rec-1").hexdigest(),
            },
            {
                "correlation_id": "corr-100",
                "event": "hold.approved",
                "actor": "approver-demo",
                "payload_sha256": hashlib.sha256(b"app-1").hexdigest(),
            },
            {
                "correlation_id": "corr-100",
                "event": "hold.released",
                "actor": "hold-desk-backend",
                "payload_sha256": hashlib.sha256(b"rel-1").hexdigest(),
            },
        ]

    def test_export_worm_chain_and_siem_forward(self):
        exported = exporter.export_batch(
            self.client,
            "hold-desk-audit",
            self._sample_events(),
            siem_host="127.0.0.1",
            siem_port=self.sink_port,
            retain_days=1,
        )
        self.assertEqual(len(exported), 3)
        fetched = [
            json.loads(self.client.get_object("hold-desk-audit", e["key"], e["version_id"]).decode("utf-8"))
            for e in exported
        ]
        exporter.verify_chain(fetched)

        # Wait briefly for async handler flush and assert all 3 RFC 5424 lines landed in SIEM sink
        lines = self.siem_log.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        for line, item in zip(lines, exported):
            self.assertTrue(line.startswith("<134>1 "))
            self.assertIn(item["record"]["record_hash"], line)
            self.assertIn("corr-100", line)

    def test_negative_tampered_record_breaks_chain(self):
        exported = exporter.export_batch(
            self.client,
            "hold-desk-audit",
            self._sample_events(),
            siem_host="127.0.0.1",
            siem_port=self.sink_port,
        )
        records = [copy.deepcopy(e["record"]) for e in exported]
        records[1]["actor"] = "tampered-actor"
        with self.assertRaisesRegex(ValueError, "tampered record detected at seq 2"):
            exporter.verify_chain(records)

    def test_negative_recomputed_single_hash_still_breaks_next_prev_hash(self):
        exported = exporter.export_batch(
            self.client,
            "hold-desk-audit",
            self._sample_events(),
            siem_host="127.0.0.1",
            siem_port=self.sink_port,
        )
        records = [copy.deepcopy(e["record"]) for e in exported]
        records[1]["actor"] = "tampered-actor"
        without = {k: v for k, v in records[1].items() if k != "record_hash"}
        records[1]["record_hash"] = exporter.compute_record_hash(without)
        with self.assertRaisesRegex(ValueError, "hash chain break at seq 3"):
            exporter.verify_chain(records)

    def test_negative_missing_record_breaks_sequence(self):
        exported = exporter.export_batch(
            self.client,
            "hold-desk-audit",
            self._sample_events(),
            siem_host="127.0.0.1",
            siem_port=self.sink_port,
        )
        records = [exported[0]["record"], exported[2]["record"]]
        with self.assertRaisesRegex(ValueError, "sequence break"):
            exporter.verify_chain(records)

    def test_negative_delete_before_retention_refused(self):
        exported = exporter.export_batch(
            self.client,
            "hold-desk-audit",
            self._sample_events(),
            siem_host="127.0.0.1",
            siem_port=self.sink_port,
            retain_days=1,
        )
        first = exported[0]
        status, body = self.client.delete_object_version(
            "hold-desk-audit", first["key"], first["version_id"]
        )
        self.assertEqual(status, 403)
        self.assertIn(b"AccessDenied", body)
        # Confirm object is still readable and intact
        still_there = json.loads(
            self.client.get_object("hold-desk-audit", first["key"], first["version_id"]).decode("utf-8")
        )
        self.assertEqual(still_there["record_hash"], first["record"]["record_hash"])

    def test_negative_zero_retention_rejected(self):
        with self.assertRaisesRegex(ValueError, "retain_days must be >= 1"):
            self.client.put_worm_object("hold-desk-audit", "audit/000001.json", b"{}", retain_days=0)


if __name__ == "__main__":
    unittest.main()
