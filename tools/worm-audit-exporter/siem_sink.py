#!/usr/bin/env python3
"""Minimal local TCP RFC 5424 syslog SIEM sink for CI verification (no OpenSearch)."""

from __future__ import annotations

import argparse
import socketserver
import threading
from pathlib import Path


def start_siem_sink(host: str, port: int, out_file: Path) -> tuple[socketserver.ThreadingTCPServer, threading.Thread]:
    lock = threading.Lock()
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.touch()

    class SyslogHandler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            for raw in self.rfile:
                line = raw.decode("utf-8", errors="replace")
                if not line.strip():
                    continue
                with lock:
                    with out_file.open("a", encoding="utf-8") as fh:
                        fh.write(line if line.endswith("\n") else line + "\n")

    class ReusableServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    server = ReusableServer((host, port), SyslogHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def main() -> int:
    parser = argparse.ArgumentParser(description="Local TCP RFC 5424 SIEM sink")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=15140)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    server, thread = start_siem_sink(args.host, args.port, args.out)
    try:
        thread.join()
    except KeyboardInterrupt:
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
