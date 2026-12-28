"""One station-wide first print for a synchronized Ronghui customer copy.

The station is the Direct device actor. The authenticated operator and client
are part of the immutable intent. A different operator cannot turn an unknown
outcome into a new request, even across Agent restarts or a printer change.
"""
from __future__ import annotations

import re
from contextlib import nullcontext
from time import monotonic

from agent.boyi_mcp import ToolProblem
from agent.boyi_mcp.queries import _params, _print_target, _tool
from agent.tms_runtime.direct_execution import call_blocking
from shared.automation_project_authorization import canonical_sha256
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID
from shared.identity_permissions import AGENT, CONSOLE
from shared.plugin_invocation_repository import ACTIVE_INVOCATION_STATUSES

WRITE = "print_waybill_once"
READ = "query_waybill_print_status"
_OPERATION = "mcp-ronghui-customer-label-first-print"
_DEVICE = "mcp:station-label-printer"
_SOURCE = "mcp"


def _definition(name, description):
    spec = _tool(name, description, waybill_no={"type": "string", "pattern": "^[A-Za-z0-9]{4,40}$"})
    spec["inputSchema"]["properties"]["platform"]["enum"] = ["ronghui"]
    return spec


TOOLS = [
    _definition(WRITE, "真实打印一份融辉已开单的主面单客户联。仅限指定来源、到付代收保价均明确为零且确认首打的门店设备。"
                "同一主单不重打，结果不明只查状态并人工核实。queued 仅表示队列接收且平台次数已回读。"),
    _definition(READ, "只查本门店 MCP 首打记录。无记录不能证明未打印，不能以此补打。"),
]


def allowed(access, name):
    return bool(name in (WRITE, READ) and access and access.active and access.person_id
                and access.for_channel(AGENT).allows("business.query")
                and access.for_channel(CONSOLE).allows("waybill.write", read=name == READ))


def _printer(revision):
    from agent.driver_printer_settings import read_settings

    if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{32}", revision):
        raise ToolProblem("未指定获准打印融辉客户联的门店设备。")
    settings = read_settings()
    if settings.get("source") != "saved" or settings.get("revision") != revision:
        raise ToolProblem("门店打印机未保存或已更换，请先核实客户联设备。")
    return settings


def _outcome(state, accepted, verified, message):
    # executed refers to this ticket, including on a later status lookup.
    executed = None if state in ("unknown", "pending") else state == "queued"
    return {"status": state, "executed": executed, "spooler_accepted": accepted, "platform_log_verified": verified,
            "paper_confirmed": None, "retry_allowed": False, "message": message}


def _uncertain(accepted=None):
    return _outcome("unknown", accepted, False, "未能核实完整打印结果，请核对出纸和平台记录，禁止重打。")


def _blocked():
    return _outcome("blocked", False, False, "未通过原站首打、金额、门店设备或主单核验，未提交打印，请人工检查。")


def _verified():
    return _outcome("queued", True, True, "队列已接收，融辉打印次数已由 0 变为 1。实际出纸需在门店核对。")


def _receipt(row, target, request_id, label_source_account):
    if row is None:
        return _outcome("not_requested", None, False, "没有本门店 MCP 首打记录，其他入口的打印情况待核。")
    if not isinstance(row, dict):
        return _uncertain()
    args = row.get("arguments_json")
    if (row.get("operation") != _OPERATION or row.get("source") != _SOURCE or row.get("actor_id") != _DEVICE
            or row.get("request_id") != request_id or not isinstance(args, dict)
            or args.get("account_id") != label_source_account
            or any(args.get(k) != value for k, value in target.items())):
        return _uncertain()
    status, result = row.get("status"), row.get("result_json")
    if status in ACTIVE_INVOCATION_STATUSES:
        return _outcome("pending", None, False, "本次请求尚未结束，请查状态，禁止再发打印。")
    # Reconstruct only known responses. Never forward platform fields or raw errors.
    if not isinstance(result, dict):
        return _uncertain()
    if (status == "COMPLETED" and result.get("status") == "queued"
            and result.get("spooler_accepted") is True and result.get("platform_log_verified") is True):
        return _verified()
    if (status == "WRITE_OUTCOME_UNKNOWN" and result.get("status") == "blocked"
            and result.get("spooler_accepted") is False and result.get("platform_log_verified") is False):
        return _blocked()
    return _uncertain(True if result.get("spooler_accepted") is True else None)


def _send(params, waybill_connection, revision, deadline):
    from agent.tms_runtime import platform_waybill_print as labels

    no, account = params["waybill_no"], params["account_id"]
    try:
        if monotonic() >= deadline or _print_target(waybill_connection, "ronghui", no) != params:
            return _blocked()
        profile = labels._session_profile("ronghui", account)
        label = labels.ronghui_label(profile, no, timeout_sec=10, require_zero_amounts=True)
        # Null/absent is not zero. A valid primary barcode must match the exact bill.
        count = label.get("print_count")
        if type(count) is not int or count != 0:
            return _blocked()
        calls = labels._check_calls(label["calls"])
        if ([args[-1] for action, args in calls if action == "ADD_PRINT_BARCODE"] != [no]
                or [args[1:3] for action, args in calls if action == "SET_PRINT_PAGESIZE"] != [["75mm", "90mm"]]
                or sum(action == "NEWPAGE" for action, _ in calls) != 1
                or not any(action == "ADD_PRINT_TEXT" and args[-1] == labels.RONGHUI_LIAN_TYPE
                           for action, args in calls)):
            return _blocked()
        printer = _printer(revision)
    except Exception:
        return _blocked()

    return queue_first_copy(profile, no, printer, deadline, calls)


def queue_first_copy(profile, no, printer, deadline, calls, *, driver_job=None):
    """Share the last device check, single spool and count read-back with driver copies."""
    from agent import driver_native_print
    from agent.tms_runtime import driver_delivery as office
    from agent.tms_runtime import platform_waybill_print as labels

    accepted = None
    try:
        context = office.browser(timeout=5000) if driver_job is None else nullcontext()
        with context as browser:
            if monotonic() >= deadline or _printer(printer["revision"]) != printer:
                return _blocked()
            if driver_job is None:
                queued = office.spool_customer(browser, calls, host=printer["host"], printer=printer["printer"])
            else:
                queued = driver_native_print.spool(printer["host"], printer["printer"], calls, driver_job)
            if queued is not True:
                return _uncertain()
            accepted = True
        log = labels.ronghui_record_print(profile, no, timeout_sec=10, first_print_only=True)
        if (log.get("platform") == "ronghui" and log.get("waybill_no") == no
                and log.get("submitted") is True and log.get("verified") is True
                and type(log.get("print_count")) is int and log["print_count"] == 1):
            return _verified()
    except Exception:
        pass  # Neither spooler nor log is retryable after a possible PRINT.
    return _uncertain(accepted)


async def execute(name, arguments, *, invocations, principal, waybill_connection, access,
                  label_printer_revision="", label_source_account="", client_id="", order_ref=None):
    if not allowed(access, name) or not isinstance(principal, dict) or (
        principal.get("actor_type") != "mcp" or principal.get("authenticated_by") != "mcp_client"
        or not re.fullmatch(r"[1-9][0-9]*", str(principal.get("actor_id", "")))
    ):
        raise ToolProblem("未授权访问门店打印。")
    if (not isinstance(label_source_account, str) or not label_source_account.strip()
            or label_source_account != label_source_account.strip() or label_source_account == "*"):
        raise ToolProblem("未配置门店客户联的授权来源账号。")
    if order_ref is not None and (not isinstance(order_ref, str) or not re.fullmatch("[a-f0-9]{64}", order_ref)):
        raise ToolProblem("打印订单引用不完整。")
    target = _params("inspect_print_label", arguments)
    if target["platform"] != "ronghui":
        raise ToolProblem("该平台未核实首打记录和日志回读，不能自动出纸。")
    no = target["waybill_no"]
    request_id = canonical_sha256(target)
    key = canonical_sha256([_SOURCE, _DEVICE, _OPERATION, request_id])

    async def history():
        params = await call_blocking(_print_target, waybill_connection, "ronghui", no, timeout_sec=10)
        if params["account_id"] != label_source_account:
            raise ToolProblem("运单同步账号不在本门店客户联授权范围。")
        row = await call_blocking(invocations.repository.by_request, key, timeout_sec=10)
        if row is not None and order_ref is not None:
            stored = row.get("arguments_json") if isinstance(row, dict) else None
            if (not isinstance(stored, dict) or stored.get("order_ref") != order_ref
                    or stored.get("client_id") != client_id or stored.get("requested_by") != str(principal["actor_id"])):
                return params, _uncertain()
        return params, _receipt(row, target, request_id, label_source_account)

    # A missing history read is never permission to execute.
    try:
        params, previous = await invocations.call_read(operation=READ, handler=history)
    except ToolProblem:
        raise
    except Exception:
        return {**target, **_uncertain()}
    if name == READ or previous["status"] != "not_requested":
        return {**target, **previous}
    if not isinstance(client_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", client_id):
        raise ToolProblem("打印请求缺少可信客户端来源。")
    try:
        await call_blocking(_printer, label_printer_revision, timeout_sec=5)
    except ToolProblem:
        raise
    except Exception:
        raise ToolProblem("无法确认门店设备或运单来源，未发起打印。") from None

    deadline = monotonic() + 40

    async def send():
        return await call_blocking(_send, params, waybill_connection, label_printer_revision, deadline,
                                   timeout_sec=85)

    try:
        account = params["account_id"]
        await invocations.call_business(
            operation=_OPERATION, source=_SOURCE, actor_id=_DEVICE, request_id=request_id,
            arguments={**params, "requested_by": str(principal["actor_id"]), "client_id": client_id,
                       "printer_revision": label_printer_revision, **({"order_ref": order_ref} if order_ref else {})},
            account_ids=(account,),
            resource_keys=(("business", "driver-printer", "station", "admin"),
                           ("business", "driver-print", SETTLEMENT_ACCOUNT_ID, no),
                           ("business", "platform-waybill-print-log", account, no)),
            handler=send, write=True, verify=lambda result: result == _verified(),
        )
        current, result = await invocations.call_read(operation=READ, handler=history)
        if current != params or result["status"] == "not_requested":
            result = _uncertain()
    except Exception:
        # A lost acknowledgement must never look like a denial before transmission.
        result = _uncertain()
    return {**target, **result}
