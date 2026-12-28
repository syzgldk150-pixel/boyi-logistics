"""A single, neutral acknowledgement. No free text, files, calls, promises or financial decisions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from time import monotonic

from agent.automatic_service_claims import Claim
from agent.boyi_mcp import ToolProblem, after_sales, plugin_gate, transport
from agent.tms_runtime import monitoring, monitoring_ronghui
from agent.tms_runtime.account_manager import get_account_manager
from agent.boyi_mcp.service_submission import Submission
from agent.tms_runtime.scripts import original_page_processing as original
from shared.automation_project_authorization import canonical_sha256
from shared.automatic_service_rules import ronghui_work_order_reply_blocked

ACK = "acknowledge_service_work_order"
STATUS = "inspect_service_acknowledgement"
_REPLY = "已收到催派诉求，将核实派送进度。"
_OPERATION = "mcp-ronghui-work-acknowledgement"
ACTION = Submission(ACK, _OPERATION, "mcp:service-work-ack", "response_verified")
_ALLOWED = re.compile(r"(?:请)?(?:尽快)?(?:安排派送|派送|催派|跟进派送进度)[。！!]?")
_FORMAT = "%Y-%m-%d %H:%M:%S"


@dataclass(frozen=True, repr=False)
class Pending:
    platform = "ronghui"
    code: str
    carrier_account: str
    number: str
    message: str
    created: str
    deadline: str

    @property
    def ticket(self):
        # One platform work order cannot be acknowledged twice across accounts or clients.
        return canonical_sha256([_OPERATION, "ronghui", self.code])

    @property
    def review(self):
        return canonical_sha256([self.ticket, self.carrier_account, self.number, self.message,
                                 self.created, self.deadline, _REPLY])


def _valid_time(when, created, deadline):
    return (datetime.strptime(created, _FORMAT) <= when < datetime.strptime(deadline, _FORMAT)
            and when.date().isoformat() == created[:10])


def _now():
    return datetime.now(original.base.SHANGHAI_TZ).replace(tzinfo=None)


def eligible(row, accounts):
    """Require a complete first-response item for a known reminder and no other request."""
    try:
        actions = row["actions"]
        item, account = actions["item"], actions["account_id"]
        specs = [s for s in actions["specs"] if s["kind"] == "work_order" and s["operation"] == "respond"]
        code = item["external_id"]
        number = item["BILL_CODE"]
        if (row["status_label"] != monitoring_ronghui.STATE_LABELS["2"] or row.get("partial") is not False
                or actions["platform"] != "ronghui" or account not in accounts
                or len(specs) != 1 or specs[0].get("blocked") or row["id"] != code
                or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", code)
                or item["WORK_TYPE"] != "咨询单" or item["WORK_NAME"] != "催派" or row["title"] != "催派"
                or row["waybill_no"] != number or transport._main_bill("ronghui", number) != number):
            return None
        text, end = row["content"].strip().split("\n")
        deadline = end.removeprefix("响应截止：")
        if (not _ALLOWED.fullmatch(text) or deadline == end or not _valid_time(_now(), row["occurred_at"], deadline)):
            return None
        return Pending(code, account, number, text, row["occurred_at"], deadline)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _scope(account_id):
    descriptor = get_account_manager().require_active_binding_descriptor(account_id)
    matches = [(site, profile, name) for site, (profile, name, key) in monitoring_ronghui.ACCOUNTS_BY_SITE.items()
               if key == account_id]
    if (descriptor["account_id"] != account_id or descriptor["system"] != "ronghui" or len(matches) != 1
            or matches[0][1] != descriptor["session_profile"]):
        raise ToolProblem("客服账号与消息中心范围不一致。")
    return matches[0]


def send_native(task, station, deadline):
    """Re-read the native button, row, response count, site and terms before the first save."""
    account = None
    claim = Claim(station.connection_factory, "ronghui", "response", task.code, task.carrier_account, "mcp")
    try:
        bound = _scope(task.carrier_account)
        site, profile, label = bound
        account = monitoring_ronghui._open_account(profile, label, task.carrier_account, monitoring._open_session)
        if account.site != site or not account.site_code or not account.employee_code:
            return ACTION.outcome("blocked")
        current = monitoring_ronghui._work_items(account, monitoring_ronghui.SOURCES["ronghui:work_response"])
        matching = [row for row in current if row.get("id") == task.code]
        if len(matching) != 1 or eligible(matching[0], [task.carrier_account]) != task:
            return ACTION.outcome("blocked")

        def guard(row, user, stamp, count):
            # A freshly read work order must still be unhandled and owned by this station.
            live = row.get("WORK_CONTENT")
            gate = station.plugins
            grant = gate.grant
            access = gate.policy.identity_access.account(grant.account_id)
            from agent.boyi_mcp import service_desk
            if (count != 0 or ronghui_work_order_reply_blocked(row, _REPLY)
                    or row.get("RESPONSE_DATE") or row.get("VERDICT_DATE")
                    or row.get("APPEAL_STATUS") not in (None, "", 0, "0")
                    or row.get("WORK_ORDER_CODE") != task.code or row.get("BILL_CODE") != task.number
                    or row.get("WORK_STATE") != monitoring_ronghui.STATE_LABELS["2"]
                    or row.get("WORK_TYPE") != "咨询单" or row.get("WORK_NAME") != "催派"
                    or not isinstance(live, str) or live.strip() != task.message
                    or row.get("REGISTER_DATE") != task.created or row.get("FIRST_RESPONSE_END_DATE") != task.deadline
                    or row.get("RESPONSIBLE_PARTY") != site
                    or user.get("loginSiteName") != site or user.get("loginSiteCode") != account.site_code
                    or user.get("loginEmpCode") != account.employee_code
                    or not _valid_time(datetime.strptime(stamp, _FORMAT), task.created, task.deadline)
                    or not _valid_time(_now(), task.created, task.deadline)
                    or not service_desk.allowed(ACK, access, station) or access.person_id != grant.person_id
                    or not plugin_gate.allowed(access, plugin_gate.PLANNING)
                    or ACK not in grant.tools or STATUS not in grant.tools
                    or task.carrier_account not in after_sales._accounts(station.connection_factory, "ronghui")
                    or _scope(task.carrier_account) != bound):
                raise ValueError
            gate._resolve(gate._actor(plugin_gate.PLANNING))
            if monotonic() >= deadline or datetime.now(timezone.utc) >= grant.expires:
                raise ValueError
            claim.reserve()

        result = original._work_order_process(account.session, "respond", matching[0]["actions"]["item"],
                                              {"HANDLE_CONTENT": _REPLY}, before_save=guard)
        if claim.started and result.get("ok") is True and result.get("verified") is True and result.get("external_id") == task.code:
            claim.verify()
            return ACTION.outcome("verified")
    except Exception:
        pass
    finally:
        if account:
            try:
                account.session.close()
            except Exception:
                pass
    return ACTION.outcome("unknown" if claim.started else "blocked")
