"""A single assigned Ronghui bill. Never take the next driver job or send a signature."""
from __future__ import annotations

import re
from functools import partial

from agent import driver_worker
from agent.boyi_mcp import ToolProblem, delivery, fulfillment_archive, fulfillment_print
from agent.tms_runtime import driver_delivery as office
from agent.tms_runtime.direct_execution import call_blocking
from shared.driver_dispatch import check, rows
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID
from shared.identity_permissions import CONSOLE

INSPECT = "inspect_driver_print_job"
PROCESS = "process_driver_print_job"
SCANS = "inspect_delivery_scans"
EVIDENCE = "verify_delivery_evidence"
ARCHIVE_INSPECT = fulfillment_archive.INSPECT
ARCHIVE = fulfillment_archive.WRITE
ARCHIVE_TOOLS = frozenset({ARCHIVE_INSPECT, ARCHIVE})
READ = frozenset({INSPECT, SCANS, EVIDENCE, ARCHIVE_INSPECT})
WRITE = frozenset({PROCESS, ARCHIVE})
WRITE_STATUS = {PROCESS: INSPECT, ARCHIVE: ARCHIVE_INSPECT}
_REFERENCES = {PROCESS: "print_ref", ARCHIVE: "archive_ref"}


def _tool(name, description):
    spec = delivery._tool(name, description)
    if name in WRITE:
        schema = spec["inputSchema"]
        field = _REFERENCES[name]
        schema["properties"][field] = {"type": "string", "pattern": delivery._REF}
        schema["required"].append(field)
    return spec


TOOLS = [
    _tool(ARCHIVE_INSPECT, "核对融辉司机派方回单归档。仅签收、派方登记、原件与条码核实齐全且未归档时返回 archive_ref。"
                          "仅 archived 表示审计、归档记录与 NAS 原件回读一致。"),
    _tool(ARCHIVE, "按 inspect_receipt_archive 本票 archive_ref 将司机回单原件归档到门店 NAS 并回读。不发布客户链接，"
                  "不写平台，不覆盖文件，结果不明禁止重传。"),
    _tool(INSPECT, "查融辉大祥 S 站司机已发起的签收联任务。仅唯一待首打任务和已保存设备返回 print_ref。队列状态不证明出纸。"),
    _tool(PROCESS, "实际执行司机已申请的单票签收联首打。仅用 inspect_driver_print_job 的 print_ref。"
                   "不创建新任务，不补打，结果不明查原任务及设备，禁止重试。"),
    _tool(SCANS, "核对融辉大祥 S 站已派单的本地到货件数、原站主单件数、放货、签收轨迹及回单要求。不会登记扫描。"),
    _tool(EVIDENCE, "按融辉原站主单和回单号复验司机原图摘要与条码，分别核实原站签收扫描、签收照和派方登记。"
                    "不返回图片，不认定上传文件与原图相同，不签收、不补传、不审核。"),
]


def allowed(access, name):
    if name not in READ | WRITE or not delivery.allowed(access, delivery.PROCESS if name in WRITE else delivery.INSPECT):
        return False
    return name not in ARCHIVE_TOOLS or access.for_channel(CONSOLE).allows("receipt.share", read=name in READ)


def _assigned(db, number):
    with db() as cur:
        matches = rows(cur, numbers=[number])
    check(len(matches) == 1 and matches[0]["no"] == number and matches[0]["driverId"])
    return matches[0]


def _scans(db, number):
    previous = _assigned(db, number)
    session, _ = office.session()
    facts = office.query(session, number, strict_release=True)
    current = _assigned(db, number)
    check(all(previous[key] == current[key] for key in ("version", "driverId", "claimedDay")))
    arrived, total, quantity = current["arrived"], current["total"], facts["quantity"]
    check(type(arrived) is int and arrived >= 0 and type(total) is int and total > 0)
    check(type(quantity) in (int, str) and re.fullmatch("[1-9][0-9]{0,8}", str(quantity)))
    check(type(facts["signed"]) is bool and all(facts[k] is None or type(facts[k]) is bool for k in ("hold", "receipt")))
    consistent = total == int(quantity) and arrived <= total
    return {"status": "read", "executed": False, "local_arrived": arrived, "local_expected": total,
            "platform_expected": int(quantity), "counts_consistent": consistent,
            "arrival_complete": arrived == total if consistent else None, "platform_signed_scan": facts["signed"],
            "released": None if facts["hold"] is None else not facts["hold"], "receipt_required": facts["receipt"]}


async def execute(name, arguments, *, connection_factory, invocations, principal, access, receipt_archive_store=None):
    if (not allowed(access, name) or not isinstance(principal, dict) or not connection_factory or not invocations
            or principal.get("authenticated_by") != "mcp_client" or principal.get("actor_type") != "mcp"
            or not re.fullmatch(r"[1-9][0-9]{0,19}", str(principal.get("actor_id")))):
        raise ToolProblem("未取得门店派送权限或缺少受控服务。")
    if name in ARCHIVE_TOOLS and receipt_archive_store is None:
        raise ToolProblem("未接入门店回单归档。")
    fields = {"platform", "waybill_no"} | ({_REFERENCES[name]} if name in WRITE else set())
    if (not isinstance(arguments, dict) or set(arguments) != fields or arguments.get("platform") != "ronghui"
            or not isinstance(arguments.get("waybill_no"), str)
            or not re.fullmatch(delivery._NUMBER, arguments["waybill_no"])):
        raise ToolProblem("仅限已派送的融辉主单，不接受额外字段。")
    number = arguments["waybill_no"]
    db = partial(driver_worker.transaction, connection_factory)
    if name in WRITE:
        reference = arguments[_REFERENCES[name]]
        if not isinstance(reference, str) or not re.fullmatch(delivery._REF, reference):
            raise ToolProblem("需要该票当前任务的有效引用。")
        actor = str(principal["actor_id"])
        if name == PROCESS:
            result = await fulfillment_print.process(db, invocations, number, reference, actor)
        else:
            result = await fulfillment_archive.archive(db, invocations, receipt_archive_store, number, reference, actor)
            if not result:
                raise ToolProblem("门店任务暂不可受理，未发起归档。")
    elif name == ARCHIVE_INSPECT:
        result = await fulfillment_archive.inspect(db, invocations, receipt_archive_store, number)
    else:
        read = {INSPECT: fulfillment_print.inspect, SCANS: _scans, EVIDENCE: fulfillment_archive.evidence}[name]

        async def handler():
            return await call_blocking(read, db, number, timeout_sec=60)

        try:
            result = await invocations.call_read(operation=name, handler=handler,
                                                 account_ids=() if name == INSPECT else (SETTLEMENT_ACCOUNT_ID,))
        except Exception:
            raise ToolProblem("未能核实门店任务、原站资料或凭证一致性。请按单号核查，勿重提。") from None
    return {"platform": "ronghui", "waybill_no": number, **result}
