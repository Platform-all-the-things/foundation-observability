#!/usr/bin/env python3
"""Joiner-mover-leaver (JML) inventory sweeper (capabilities A6 / S1.4).

Detects:
  - orphaned_tool_grant: tool grant whose owner is missing/departed or whose agent is missing/retired
  - expired_virtual_key: active virtual key past expires_at
  - ownerless_virtual_key: active virtual key with missing/departed owner
  - retired_agent_identity: agent identity marked retired or owned by a departed/missing owner

Dry-run is the default: findings are reported and zero records are mutated unless
--revoke is explicitly passed. Still-owned, active, unexpired records are never touched.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any


def _parse_iso8601(value: str) -> dt.datetime:
    normalized = value.replace("Z", "+00:00")
    parsed = dt.datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def sweep_inventory(
    inventory: dict[str, Any],
    *,
    revoke: bool = False,
    now: dt.datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    current = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    updated = copy.deepcopy(inventory)

    owners_by_id = {
        str(o.get("id", "")): o
        for o in updated.get("owners", [])
        if o.get("id")
    }
    active_owners = {
        oid for oid, o in owners_by_id.items() if o.get("status") == "active"
    }
    agents_by_id = {
        str(a.get("id", "")): a
        for a in updated.get("agents", [])
        if a.get("id")
    }

    findings: list[dict[str, Any]] = []
    revoked_count = 0

    def _maybe_revoke(record: dict[str, Any]) -> bool:
        nonlocal revoked_count
        if not revoke:
            return False
        record["status"] = "revoked"
        record["revoked_at"] = current.isoformat().replace("+00:00", "Z")
        revoked_count += 1
        return True

    # 1. Retired or ownerless agent identities
    for agent in updated.get("agents", []):
        if agent.get("status") == "revoked":
            continue
        owner = str(agent.get("owner") or "")
        reasons: list[str] = []
        if agent.get("status") == "retired":
            reasons.append("agent_status_retired")
        if not owner or owner not in active_owners:
            reasons.append("owner_missing_or_departed")
        if reasons:
            did_revoke = _maybe_revoke(agent)
            findings.append(
                {
                    "kind": "retired_agent_identity",
                    "id": agent.get("id"),
                    "owner": owner,
                    "reasons": reasons,
                    "revoked": did_revoke,
                }
            )

    # Active agents AFTER inspecting retirement status
    active_agents = {
        aid
        for aid, a in agents_by_id.items()
        if a.get("status") == "active" and str(a.get("owner") or "") in active_owners
    }

    # 2. Orphaned tool grants
    for grant in updated.get("tool_grants", []):
        if grant.get("status") != "active":
            continue
        owner = str(grant.get("owner") or "")
        agent_id = str(grant.get("agent") or "")
        reasons = []
        if not owner or owner not in active_owners:
            reasons.append("owner_missing_or_departed")
        if not agent_id or agent_id not in active_agents:
            reasons.append("agent_missing_or_retired")
        if reasons:
            did_revoke = _maybe_revoke(grant)
            findings.append(
                {
                    "kind": "orphaned_tool_grant",
                    "id": grant.get("id"),
                    "agent": agent_id,
                    "owner": owner,
                    "tool": grant.get("tool"),
                    "reasons": reasons,
                    "revoked": did_revoke,
                }
            )

    # 3. Expired or ownerless virtual-key records
    for key in updated.get("virtual_keys", []):
        if key.get("status") != "active":
            continue
        owner = str(key.get("owner") or "")
        expires_raw = str(key.get("expires_at") or "")
        if not owner or owner not in active_owners:
            did_revoke = _maybe_revoke(key)
            findings.append(
                {
                    "kind": "ownerless_virtual_key",
                    "id": key.get("id"),
                    "owner": owner,
                    "reasons": ["owner_missing_or_departed"],
                    "revoked": did_revoke,
                }
            )
            continue
        if expires_raw:
            try:
                expires_at = _parse_iso8601(expires_raw)
            except ValueError:
                expires_at = current
            if expires_at <= current:
                did_revoke = _maybe_revoke(key)
                findings.append(
                    {
                        "kind": "expired_virtual_key",
                        "id": key.get("id"),
                        "owner": owner,
                        "expires_at": expires_raw,
                        "reasons": ["virtual_key_expired"],
                        "revoked": did_revoke,
                    }
                )

    report = {
        "mode": "revoke" if revoke else "dry_run",
        "checked_at": current.isoformat().replace("+00:00", "Z"),
        "findings_count": len(findings),
        "revoked_count": revoked_count,
        "findings": findings,
    }
    return report, updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JML inventory sweeper (dry-run by default)")
    parser.add_argument("--inventory", required=True, type=Path, help="Path to inventory JSON")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report")
    parser.add_argument(
        "--revoke",
        action="store_true",
        help="Explicitly revoke findings (default is dry-run with zero mutations)",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Write revoked inventory back to --inventory (requires --revoke)",
    )
    parser.add_argument(
        "--write-inventory",
        type=Path,
        default=None,
        help="Write resulting inventory JSON to this path",
    )
    args = parser.parse_args(argv)

    if args.in_place and not args.revoke:
        print(
            json.dumps({"ok": False, "error": "--in-place requires explicit --revoke flag"}),
            file=sys.stderr,
        )
        return 2

    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    report, updated = sweep_inventory(inventory, revoke=args.revoke)

    rendered = json.dumps(report, indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")

    if args.revoke and args.in_place:
        args.inventory.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    elif args.write_inventory is not None:
        args.write_inventory.parent.mkdir(parents=True, exist_ok=True)
        args.write_inventory.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")

    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
