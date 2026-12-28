#!/usr/bin/env python3
"""Hash-chained WORM audit exporter and local RFC 5424 SIEM forwarder (Row 42).

Writes append-only, hash-chained audit records (hash-only payloads per D-2) to
an S3 Object-Lock-enabled store (MinIO in COMPLIANCE mode) and forwards each
record to a local TCP RFC 5424 syslog SIEM sink. Uses only the Python standard
library (AWS Signature V4 implemented directly).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

GENESIS_HASH = "GENESIS"


def canonical_json(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_record_hash(record_without_hash: dict) -> str:
    return hashlib.sha256(canonical_json(record_without_hash)).hexdigest()


def build_chained_record(
    seq: int,
    prev_hash: str,
    correlation_id: str,
    event: str,
    actor: str,
    payload_sha256: str,
    at: str | None = None,
) -> dict:
    if seq < 1:
        raise ValueError("seq must be >= 1")
    if seq == 1 and prev_hash != GENESIS_HASH:
        raise ValueError("first record must link to GENESIS")
    body = {
        "seq": seq,
        "at": at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "correlation_id": correlation_id,
        "event": event,
        "actor": actor,
        "payload_sha256": payload_sha256,
        "prev_hash": prev_hash,
    }
    return {**body, "record_hash": compute_record_hash(body)}


def verify_chain(records: list[dict]) -> None:
    if not records:
        raise ValueError("audit chain is empty")
    expected_prev = GENESIS_HASH
    for idx, rec in enumerate(records, start=1):
        if rec.get("seq") != idx:
            raise ValueError(f"sequence break at index {idx}: got seq={rec.get('seq')!r}")
        if rec.get("prev_hash") != expected_prev:
            raise ValueError(
                f"hash chain break at seq {idx}: expected prev_hash={expected_prev}, "
                f"got {rec.get('prev_hash')!r}"
            )
        without_hash = {k: v for k, v in rec.items() if k != "record_hash"}
        expected_hash = compute_record_hash(without_hash)
        if rec.get("record_hash") != expected_hash:
            raise ValueError(
                f"tampered record detected at seq {idx}: expected record_hash={expected_hash}, "
                f"got {rec.get('record_hash')!r}"
            )
        expected_prev = expected_hash


def _sd_escape(val: object) -> str:
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("]", "\\]").replace("\r", " ").replace("\n", " ")


def _syslog_token(val: object, fallback: str = "-") -> str:
    s = "".join(ch for ch in str(val) if 33 <= ord(ch) <= 126)
    return s[:128] or fallback


def format_syslog_rfc5424(record: dict, hostname: str = "hold-desk-audit") -> str:
    # PRI 134 = local0 (16) * 8 + info (6)
    ts = _syslog_token(record["at"])
    host = _syslog_token(hostname, "hold-desk-audit")
    corr = _syslog_token(record["correlation_id"])
    sd = (
        f'[audit@32473 seq="{_sd_escape(record["seq"])}" '
        f'record_hash="{_sd_escape(record["record_hash"])}" '
        f'prev_hash="{_sd_escape(record["prev_hash"])}"]'
    )
    msg = json.dumps(record, sort_keys=True, separators=(",", ":")).replace("\r", "\\r").replace("\n", "\\n")
    return f"<134>1 {ts} {host} worm-exporter - {corr} {sd} {msg}\n"


# --- Backend audit chain anchor (row 52b) ------------------------------------------------------------------------
# The backend hash-chains its own audit entries (release-hold-desk-backend src/auditchain.mjs). Anchoring writes the chain's head
# hash into this WORM store, so rewriting or truncating the backend's history later can be proven against an unalterable copy.
BACKEND_GENESIS = "0" * 64


def _js_canonical(v) -> str:
    """The backend's canonical form: sorted keys, no whitespace, JSON.stringify scalars (non-ASCII kept as is)."""
    if isinstance(v, list):
        return "[" + ",".join(_js_canonical(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _js_canonical(v[k]) for k in sorted(v)) + "}"
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def verify_backend_chain(entries: list[dict], anchor: str | None = None) -> dict:
    """Same rules as the backend's verifyChain. Raises ValueError naming the first broken entry."""
    prev = BACKEND_GENESIS
    for i, entry in enumerate(entries):
        body = {k: v for k, v in entry.items() if k != "hash"}
        if body.get("seq") != i:
            raise ValueError(f"entry {i}: sequence is {body.get('seq')}, expected {i} (removed, inserted or reordered)")
        if body.get("prev") != prev:
            raise ValueError(f"entry {i}: previous hash does not match the entry before it")
        want = hashlib.sha256(prev.encode() + b"\n" + _js_canonical(body).encode("utf-8")).hexdigest()
        if want != entry.get("hash"):
            raise ValueError(f"entry {i}: content does not match its hash (edited)")
        prev = want
    if anchor is not None and not any(e.get("hash") == anchor for e in entries):
        raise ValueError("the anchored head hash is not part of this chain (history rewritten or truncated)")
    return {"ok": True, "length": len(entries), "head": prev}


def build_anchor_record(head: str, length: int, previous_anchor_hash: str = GENESIS_HASH, seq: int = 1, at: str | None = None) -> dict:
    if not (isinstance(head, str) and len(head) == 64 and all(c in "0123456789abcdef" for c in head)):
        raise ValueError("head must be a sha256 hex digest")
    if length < 1:
        raise ValueError("cannot anchor an empty chain")
    return build_chained_record(
        seq=seq, prev_hash=previous_anchor_hash, correlation_id=f"backend-audit-anchor-{length}",
        event="backend_audit_anchor", actor="hold-desk-backend", payload_sha256=head, at=at,
    )


def send_syslog_tcp(host: str, port: int, message: str, timeout: float = 5.0) -> None:
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall(message.encode("utf-8"))


def send_syslog_tls(host: str, port: int, message: str, cafile: str | None = None, timeout: float = 5.0) -> None:
    import ssl

    ctx = ssl.create_default_context(cafile=cafile)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as tls_sock:
            tls_sock.sendall(message.encode("utf-8"))


class S3WormClient:
    """Minimal SigV4 S3 client with Object Lock (COMPLIANCE retention) support."""

    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region

    def _sign(self, key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    def _signing_key(self, date_stamp: str) -> bytes:
        k_date = self._sign(("AWS4" + self.secret_key).encode("utf-8"), date_stamp)
        k_region = self._sign(k_date, self.region)
        k_service = self._sign(k_region, "s3")
        return self._sign(k_service, "aws4_request")

    def request(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None = None,
        body: bytes = b"",
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")

        parsed = urllib.parse.urlparse(self.endpoint)
        host = parsed.netloc
        payload_hash = hashlib.sha256(body).hexdigest()

        headers: dict[str, str] = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if extra_headers:
            for k, v in extra_headers.items():
                headers[k.lower()] = v

        sorted_header_keys = sorted(headers.keys())
        canonical_headers = "".join(f"{k}:{headers[k].strip()}\n" for k in sorted_header_keys)
        signed_headers = ";".join(sorted_header_keys)

        canonical_query = ""
        if query:
            pairs = sorted(
                (urllib.parse.quote(k, safe="-_.~"), urllib.parse.quote(v, safe="-_.~"))
                for k, v in query.items()
            )
            canonical_query = "&".join(f"{k}={v}" for k, v in pairs)

        canonical_uri = urllib.parse.quote(path, safe="/-_.~")
        canonical_request = "\n".join(
            [method, canonical_uri, canonical_query, canonical_headers, signed_headers, payload_hash]
        )

        credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signature = hmac.new(
            self._signing_key(date_stamp),
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        auth_header = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        url = f"{self.endpoint}{canonical_uri}"
        if canonical_query:
            url = f"{url}?{canonical_query}"

        req_headers = {k: v for k, v in headers.items() if k != "host"}
        req_headers["Authorization"] = auth_header

        req = urllib.request.Request(url, data=body if method in ("PUT", "POST") else None, headers=req_headers, method=method)
        try:
            # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- the URL is built from the operator-configured object store endpoint and bucket, not request input
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, resp_headers, resp.read()
        except urllib.error.HTTPError as err:
            resp_headers = {k.lower(): v for k, v in err.headers.items()}
            return err.code, resp_headers, err.read()

    def create_worm_bucket(self, bucket: str) -> None:
        status, _, resp_body = self.request(
            "PUT",
            f"/{bucket}",
            extra_headers={"x-amz-bucket-object-lock-enabled": "true"},
        )
        if status not in (200, 409):
            raise RuntimeError(f"failed to create WORM bucket {bucket}: HTTP {status} {resp_body!r}")

    def put_worm_object(self, bucket: str, key: str, data: bytes, retain_days: int = 1) -> str:
        if retain_days < 1:
            raise ValueError("retain_days must be >= 1 for WORM compliance")
        retain_until = (datetime.now(timezone.utc) + timedelta(days=retain_days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        content_md5 = base64.b64encode(hashlib.md5(data).digest()).decode("ascii")
        status, headers, resp_body = self.request(
            "PUT",
            f"/{bucket}/{key}",
            body=data,
            extra_headers={
                "content-type": "application/json",
                "content-md5": content_md5,
                "x-amz-object-lock-mode": "COMPLIANCE",
                "x-amz-object-lock-retain-until-date": retain_until,
            },
        )
        if status not in (200, 201):
            raise RuntimeError(f"PUT WORM object {key} failed: HTTP {status} {resp_body!r}")
        version_id = headers.get("x-amz-version-id", "")
        if not version_id:
            raise RuntimeError(f"WORM store did not return x-amz-version-id for {key}")
        return version_id

    def get_object(self, bucket: str, key: str, version_id: str | None = None) -> bytes:
        query = {"versionId": version_id} if version_id else None
        status, _, resp_body = self.request("GET", f"/{bucket}/{key}", query=query)
        if status != 200:
            raise RuntimeError(f"GET {key} failed: HTTP {status} {resp_body!r}")
        return resp_body

    def delete_object_version(self, bucket: str, key: str, version_id: str) -> tuple[int, bytes]:
        status, _, resp_body = self.request(
            "DELETE", f"/{bucket}/{key}", query={"versionId": version_id}
        )
        return status, resp_body


def export_batch(
    client: S3WormClient,
    bucket: str,
    events: list[dict],
    siem_host: str,
    siem_port: int,
    retain_days: int = 1,
) -> list[dict]:
    client.create_worm_bucket(bucket)
    exported: list[dict] = []
    prev_hash = GENESIS_HASH
    for seq, item in enumerate(events, start=1):
        rec = build_chained_record(
            seq=seq,
            prev_hash=prev_hash,
            correlation_id=item["correlation_id"],
            event=item["event"],
            actor=item["actor"],
            payload_sha256=item["payload_sha256"],
            at=item.get("at"),
        )
        key = f"audit/{seq:06d}.json"
        version_id = client.put_worm_object(bucket, key, canonical_json(rec), retain_days=retain_days)
        send_syslog_tcp(siem_host, siem_port, format_syslog_rfc5424(rec))
        exported.append({"key": key, "version_id": version_id, "record": rec})
        prev_hash = rec["record_hash"]
    return exported


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WORM audit exporter and SIEM forwarder")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export-sample", help="Export sample hash-chained audit records to WORM store + SIEM")
    p_exp.add_argument("--endpoint", required=True)
    p_exp.add_argument("--bucket", default="hold-desk-audit")
    p_exp.add_argument("--access-key", required=True)
    p_exp.add_argument("--secret-key", required=True)
    p_exp.add_argument("--siem-host", default="127.0.0.1")
    p_exp.add_argument("--siem-port", type=int, required=True)
    p_exp.add_argument("--retain-days", type=int, default=1)
    p_exp.add_argument("--state-out", type=Path, required=True)

    p_anc = sub.add_parser("anchor", help="Write the backend audit chain head into the WORM store (and the SIEM)")
    p_anc.add_argument("--endpoint", required=True)
    p_anc.add_argument("--bucket", default="hold-desk-audit")
    p_anc.add_argument("--access-key", required=True)
    p_anc.add_argument("--secret-key", required=True)
    p_anc.add_argument("--siem-host", default="127.0.0.1")
    p_anc.add_argument("--siem-port", type=int, required=True)
    p_anc.add_argument("--retain-days", type=int, default=1)
    p_anc.add_argument("--chain", type=Path, required=True, help="JSON file with the backend's audit entries (GET /api/audit)")
    p_anc.add_argument("--state-out", type=Path, required=True)

    p_chk = sub.add_parser("check-anchor", help="Prove the backend's audit entries still contain the anchored head")
    p_chk.add_argument("--endpoint", required=True)
    p_chk.add_argument("--bucket", default="hold-desk-audit")
    p_chk.add_argument("--access-key", required=True)
    p_chk.add_argument("--secret-key", required=True)
    p_chk.add_argument("--chain", type=Path, required=True)
    p_chk.add_argument("--state", type=Path, required=True)

    p_ver = sub.add_parser("verify-file", help="Verify hash chain from a JSON array file")
    p_ver.add_argument("--file", type=Path, required=True)

    p_del = sub.add_parser("try-delete", help="Attempt to delete a locked object version (expected HTTP 403)")
    p_del.add_argument("--endpoint", required=True)
    p_del.add_argument("--bucket", default="hold-desk-audit")
    p_del.add_argument("--access-key", required=True)
    p_del.add_argument("--secret-key", required=True)
    p_del.add_argument("--key", required=True)
    p_del.add_argument("--version-id", required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "anchor":
            entries = json.loads(args.chain.read_text(encoding="utf-8"))
            result = verify_backend_chain(entries)  # never anchor a chain that does not verify
            client = S3WormClient(args.endpoint, args.access_key, args.secret_key)
            client.create_worm_bucket(args.bucket)
            rec = build_anchor_record(result["head"], result["length"])
            key = f"anchors/{result['length']:06d}.json"
            version_id = client.put_worm_object(args.bucket, key, canonical_json(rec), retain_days=args.retain_days)
            send_syslog_tcp(args.siem_host, args.siem_port, format_syslog_rfc5424(rec))
            args.state_out.write_text(json.dumps({"key": key, "version_id": version_id, "record": rec}, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "anchored", "length": result["length"], "head": result["head"]}))
            return 0
        if args.cmd == "check-anchor":
            state = json.loads(args.state.read_text(encoding="utf-8"))
            client = S3WormClient(args.endpoint, args.access_key, args.secret_key)
            stored = json.loads(client.get_object(args.bucket, state["key"], state["version_id"]).decode("utf-8"))
            result = verify_backend_chain(json.loads(args.chain.read_text(encoding="utf-8")), anchor=stored["payload_sha256"])
            print(json.dumps({"status": "anchor_holds", **result}))
            return 0
        if args.cmd == "export-sample":
            client = S3WormClient(args.endpoint, args.access_key, args.secret_key)
            sample = [
                {
                    "correlation_id": "corr-drill-001",
                    "event": "hold.recommended",
                    "actor": "hold-desk-credit",
                    "payload_sha256": hashlib.sha256(b"hold-1001-rec").hexdigest(),
                },
                {
                    "correlation_id": "corr-drill-001",
                    "event": "hold.approved",
                    "actor": "approver-demo",
                    "payload_sha256": hashlib.sha256(b"hold-1001-approve").hexdigest(),
                },
                {
                    "correlation_id": "corr-drill-001",
                    "event": "hold.released",
                    "actor": "hold-desk-backend",
                    "payload_sha256": hashlib.sha256(b"hold-1001-release").hexdigest(),
                },
            ]
            exported = export_batch(
                client,
                args.bucket,
                sample,
                siem_host=args.siem_host,
                siem_port=args.siem_port,
                retain_days=args.retain_days,
            )
            # Read back every record from WORM store and verify chain end-to-end
            fetched = [
                json.loads(client.get_object(args.bucket, item["key"], item["version_id"]).decode("utf-8"))
                for item in exported
            ]
            verify_chain(fetched)
            args.state_out.write_text(json.dumps(exported, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "exported_and_verified", "count": len(exported)}))
            return 0

        if args.cmd == "verify-file":
            records = json.loads(args.file.read_text(encoding="utf-8"))
            verify_chain(records)
            print(json.dumps({"status": "chain_valid", "count": len(records)}))
            return 0

        if args.cmd == "try-delete":
            client = S3WormClient(args.endpoint, args.access_key, args.secret_key)
            status, body = client.delete_object_version(args.bucket, args.key, args.version_id)
            body_text = body.decode("utf-8", errors="replace")
            print(json.dumps({"status_code": status, "body": body_text}))
            refused = status == 403 or (status == 400 and "worm" in body_text.lower())
            return 0 if refused else 1
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
