"""Idempotent private service requests backed by Direct, independent from native source claims."""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

from agent.boyi_mcp import desk, plugin_gate
from agent.tms_runtime.direct_execution import call_blocking
from shared.automation_project_authorization import canonical_sha256
from shared.plugin_invocation_repository import ACTIVE_INVOCATION_STATUSES

_SOURCE = "mcp"


@dataclass(frozen=True)
class Submission:
    tool: str
    operation: str
    actor: str
    verified_field: str

    def outcome(self, status):
        executed = True if status == "verified" else False if status in {"blocked", "not_requested"} else None
        return {"status": status, "executed": executed, self.verified_field: status == "verified", "retry_allowed": False}

    async def inspect(self, platform, ticket, station):
        key = canonical_sha256([_SOURCE, self.actor, self.operation, ticket])
        row = await call_blocking(station.invocations.repository.by_request, key, timeout_sec=8)
        if row is None:
            return self.outcome("not_requested")
        args = row.get("arguments_json") or {}
        if (row.get("operation") != self.operation or row.get("request_id") != ticket
                or row.get("actor_id") != self.actor or row.get("source") != _SOURCE
                or args.get("platform") != platform or args.get("ticket_ref") != ticket
                or args.get("requested_by") != plugin_gate.subject(station.plugins.grant)):
            return self.outcome("blocked")
        if row.get("status") in ACTIVE_INVOCATION_STATUSES:
            return self.outcome("pending")
        if row.get("status") == "COMPLETED" and row.get("result_json") == self.outcome("verified"):
            return self.outcome("verified")
        if row.get("status") == "WRITE_OUTCOME_UNKNOWN" and row.get("result_json") == self.outcome("blocked"):
            return self.outcome("blocked")
        return self.outcome("unknown")

    async def submit(self, task, station, live, send_native):
        previous = await self.inspect(task.platform, task.ticket, station)
        if previous["status"] != "not_requested":
            return previous
        await desk.access_for(self.tool, station, live, direct=True)
        until = monotonic() + 90

        async def send():
            try:
                await desk.access_for(self.tool, station, live, direct=True)
            except Exception:
                return self.outcome("blocked")
            return await call_blocking(send_native, task, station, until, timeout_sec=140)

        try:
            await station.invocations.call_business(
                operation=self.operation, request_id=task.ticket, source=_SOURCE, actor_id=self.actor, write=True,
                arguments={"ticket_ref": task.ticket, "review_ref": task.review, "platform": task.platform,
                           "requested_by": plugin_gate.subject(station.plugins.grant)},
                account_ids=(task.carrier_account,), resource_keys=(
                    ("business", "customer-service-process", task.carrier_account, task.code),
                    ("business", self.operation, task.platform, task.ticket)),
                handler=send, verify=lambda outcome: outcome == self.outcome("verified"))
            result = await self.inspect(task.platform, task.ticket, station)
            if result["status"] != "not_requested":
                return result
        except Exception:
            pass
        return self.outcome("unknown")
