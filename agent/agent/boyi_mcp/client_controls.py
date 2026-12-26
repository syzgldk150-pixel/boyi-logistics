"""Console super-admin control over individual private clients, outside their tool catalog."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from agent.driver_worker import transaction
from agent.orchestration.models import OrchestrationError
from shared.automation_project_authorization import canonical_sha256
from shared.identity_permissions import AGENT


def eligible(grant, account):
    return bool(account and account.active and account.person_id == grant.person_id
                and account.for_channel(AGENT).allows("business.query")
                and grant.expires > datetime.now(timezone.utc))


def _reject():
    raise OrchestrationError("INVALID_INPUT", "客户端或授权状态已变更，请刷新列表后核对。")


@dataclass(frozen=True)
class Controls:
    factory: object = field(repr=False)
    # A form from a previous instance must never reenable a replaced grant.
    generation: str = field(default_factory=lambda: uuid4().hex, repr=False)

    def permits(self, client):
        with transaction(self.factory) as cur:
            cur.execute("SELECT suspended FROM mcp_client_controls WHERE client_id=%s", (client,))
            row = cur.fetchone()
            return row is None or row["suspended"] == 0

    def _version(self, grant, revision):
        return canonical_sha256([self.generation, grant.client_id, grant.account_id, grant.person_id, revision])

    def overview(self, endpoint):
        from agent.boyi_mcp import extended, plugin_gate, server

        writes = server.WRITES | extended.WRITES
        with transaction(self.factory) as cur:
            cur.execute("SELECT client_id,suspended,revision,changed_utc FROM mcp_client_controls")
            records = {r["client_id"]: r for r in cur.fetchall()}
        rows, accounts, unavailable = [], {}, set()
        entries = {}
        for grant in sorted(endpoint.grants.values(), key=lambda g: g.client_id):
            if grant.account_id not in accounts:
                try:
                    accounts[grant.account_id] = endpoint.identities.account(grant.account_id)
                except Exception:
                    accounts[grant.account_id] = None
                    unavailable.add(grant.account_id)
            row = records.get(grant.client_id, {})
            revision = row.get("revision", 0)
            changed = row.get("changed_utc")
            checks = list(plugin_gate.project_checks(endpoint.plugin_policy, grant.projects, entries=entries))
            rows.append({
                "projects": checks,
                "client_id": grant.client_id, "person_id": grant.person_id, "account_id": grant.account_id,
                "suspended": row.get("suspended", 0) != 0, "revision": revision,
                "version": self._version(grant, revision),
                "eligible": eligible(grant, accounts[grant.account_id]),
                "expired": grant.expires <= datetime.now(timezone.utc),
                "expires_at": grant.expires.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M"),
                "tools": sorted(grant.tools), "platforms": sorted(grant.platforms),
                "write_tools": sorted(grant.tools & writes), "identity_error": grant.account_id in unavailable,
                "changed_at": (changed.replace(tzinfo=timezone.utc).astimezone(
                    ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M") if changed else None),
            })
        return {"configured": True, "clients": rows}

    def change(self, endpoint, actor_id, payload):
        if (not isinstance(payload, dict) or set(payload) != {"client_id", "action", "version"}
                or payload["action"] not in ("resume", "suspend") or not isinstance(payload["version"], str)
                or not re.fullmatch("[a-f0-9]{64}", payload["version"])):
            _reject()
        grant = next((g for g in endpoint.grants.values() if g.client_id == payload["client_id"]), None)
        if not grant:
            _reject()
        suspend = payload["action"] == "suspend"
        if not suspend and not eligible(grant, endpoint.identities.account(grant.account_id)):
            _reject()
        client = grant.client_id
        with transaction(self.factory) as cur:
            cur.execute("""INSERT INTO mcp_client_controls (client_id,suspended,revision,changed_by,changed_utc)
                VALUES (%s,0,0,%s,UTC_TIMESTAMP(6)) ON DUPLICATE KEY UPDATE client_id=client_id""", (client, actor_id))
            cur.execute("SELECT revision,suspended FROM mcp_client_controls WHERE client_id=%s FOR UPDATE", (client,))
            row = cur.fetchone()
            if (self._version(grant, row["revision"]) != payload["version"]
                    or row["suspended"] != int(not suspend)):
                _reject()
            revision = row["revision"] + 1
            cur.execute("""UPDATE mcp_client_controls SET suspended=%s,revision=%s,changed_by=%s,
                        changed_utc=UTC_TIMESTAMP(6) WHERE client_id=%s""", (int(suspend), revision, actor_id, client))
            cur.execute("""INSERT INTO mcp_client_control_events
                        (client_id,revision,suspended,changed_by,account_id,person_id,changed_utc)
                        VALUES (%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
                        (client, revision, int(suspend), actor_id, grant.account_id, grant.person_id))
        return {"client_id": client, "revision": revision, "suspended": suspend}
