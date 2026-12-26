"""Accept exactly one freshly checked, non-financial native pickup. Never create a waybill."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from time import monotonic

from agent import automatic_service_claims as claims
from agent.boyi_mcp import after_sales, plugin_gate, service_ack
from agent.boyi_mcp.service_submission import Submission
from agent.tms_runtime import monitoring_yunda
from agent.tms_runtime.account_manager import get_account_manager
from shared.automatic_pickups import evidence
from shared.automation_project_authorization import canonical_sha256
from shared.original_page_actions import DATE_FORMAT

ACCEPT = "accept_pickup_order"
STATUS = "inspect_pickup_acceptance"
ACTION = Submission(ACCEPT, "mcp-pickup-accept", "mcp:pickup-accept", "acceptance_verified")
CATEGORIES = {"ronghui": "orders", "yunda": "transfers"}
_KINDS = {"ronghui": "order", "yunda": "transfer"}
_CONFIRMS = {"ronghui": "确认是否接单？", "yunda": "是否确认接单？"}


@dataclass(frozen=True, repr=False)
class Pending:
    platform: str
    code: str
    carrier_account: str
    created: str
    digest: str

    @property
    def ticket(self):
        return claims.reference(self.platform, "pickup", self.code)

    @property
    def review(self):
        return canonical_sha256([self.ticket, self.carrier_account, self.created, self.digest])


def eligible(row, platform, accounts):
    """The source controls the button, date, account and opaque row digest."""
    try:
        preview, actions = row["pickup_review"], row["actions"]
        account = actions["account_id"]
        code = actions["item"]["external_id"]
        buttons = [s for s in actions["specs"] if s["kind"] == _KINDS[platform] and s["operation"] == "accept"]
        if (actions["platform"] != platform or account not in accounts or row.get("partial") is True
                or row["id"] != code or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", code)
                or preview["state"] != "ready" or not re.fullmatch(r"[0-9a-f]{64}", preview["digest"])
                or len(buttons) != 1 or buttons[0].get("blocked") or buttons[0].get("confirm") != _CONFIRMS[platform]
                or platform == "yunda" and account != monitoring_yunda.YUNDA_ACCOUNT_ID):
            return None
        stamp = datetime.strptime(preview["created"], DATE_FORMAT)
        now = service_ack._now()
        if stamp.date() != now.date() or stamp > now:
            return None
        return Pending(platform, code, account, preview["created"], preview["digest"])
    except (KeyError, AttributeError, TypeError, ValueError):
        return None


def _binding(task):
    if task.platform == "ronghui":
        return service_ack._scope(task.carrier_account)
    descriptor = get_account_manager().require_active_binding_descriptor(task.carrier_account)
    if (descriptor["account_id"] != task.carrier_account or descriptor["system"] != "yunda"
            or task.carrier_account != monitoring_yunda.YUNDA_ACCOUNT_ID or descriptor["session_profile"] != "yunda"):
        raise ValueError
    return None, descriptor["session_profile"], task.carrier_account


def send_native(task, station, deadline):
    from agent.boyi_mcp import service_desk

    factory = station.connection_factory
    try:
        binding = _binding(task)
        site, profile, label = binding
    except Exception:
        return ACTION.outcome("blocked")

    def guard(row):
        gate = station.plugins
        grant = gate.grant
        access = gate.policy.identity_access.account(grant.account_id)
        actual = evidence(task.platform, row)
        key = "TX_LOGISTIC_ID" if task.platform == "ronghui" else "Replace_Id"
        if (actual != {"state": "ready", "digest": task.digest, "created": task.created}
                or str(row.get(key)) != task.code or site and row.get("PREPARE_SITE") != site
                or task.platform not in grant.platforms or not {ACCEPT, STATUS, service_desk.DAY} <= grant.tools
                or grant.person_id != access.person_id or not service_desk.allowed(ACCEPT, access, station)
                or not plugin_gate.allowed(access, plugin_gate.PLANNING)
                or task.carrier_account not in after_sales._accounts(factory, task.platform)
                or _binding(task) != binding):
            raise ValueError
        gate._resolve(gate._actor(plugin_gate.PLANNING))
        if (monotonic() >= deadline or datetime.now(timezone.utc) >= grant.expires
                or task.created[:10] != service_ack._now().date().isoformat()):
            raise ValueError

    request = {"action": "process", "kind": _KINDS[task.platform], "operation": "accept", "platform": task.platform,
               "account_id": task.carrier_account, "account_label": label, "session_profile": profile,
               "item": {"external_id": task.code}, "payload": {}}
    result = claims.submit(factory, request, origin="mcp", guard=guard)
    if result.get("ok") is True and result.get("verified") is True:
        return ACTION.outcome("verified")
    return ACTION.outcome("unknown" if result.get("error_code") == "WRITE_OUTCOME_UNKNOWN" else "blocked")
