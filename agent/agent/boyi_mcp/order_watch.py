"""Observe an independently issued order. Never open a form, reserve a number or issue a bill."""
from __future__ import annotations

from datetime import datetime, timedelta
import re

from agent.boyi_mcp import (
    ToolProblem, desk, native_orders as native, printing, queries, transport, watch_store,
)
from shared.async_work import drain_thread
from shared.automation_project_authorization import canonical_sha256
from shared.identity_permissions import AGENT, CONSOLE

REGISTER = "register_transport_order"
STATUS = "inspect_transport_order"
FOLLOW = "follow_transport_order"
PRINT = "resume_order_print"
CANCEL = "cancel_order_watch"
DAY = "review_shipping_day"
LIST = "list_transport_orders"
READ = frozenset({DAY, STATUS, LIST})
WRITES = frozenset({REGISTER, FOLLOW, PRINT, CANCEL})
NAMES = READ | WRITES
DEPENDENCIES = {
    LIST: {STATUS}, REGISTER: {STATUS}, FOLLOW: {STATUS, REGISTER, "query_tracking"},
    PRINT: {STATUS, FOLLOW, printing.READ, printing.WRITE}, CANCEL: {STATUS},
}
_UUID = {"type": "string", "minLength": 36, "maxLength": 36,
         "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"}
TOOLS = [
    queries._tool(REGISTER, "在人工正式开单前登记本日订单，order_id 用本地生成的 UUID v4。"
                  "保存原站对照摘要，不保存姓名、地址或号码原文。不领号、定价、开单或打印。",
                  order_id=_UUID, waybill={**transport._ENTRY, "required": list(native.FIELDS)}),
    queries._tool(STATUS, "只读查询本人本客户端的跟进状态，含主单号和最后处理原因。", order_id=_UUID),
    queries._tool(CANCEL, "停止等待或尚未打印的跟进。只改变本地跟进状态，不取消平台运单。", order_id=_UUID),
    queries._tool(FOLLOW, "按开单前基线与原站新单逐一比对，核对唯一单号和详情，关联后查轨迹并建议下一步。"
                  "打印中断时只查原凭据更新状态。涉及款项或候选不唯一时停止自动处理。", order_id=_UUID),
    queries._tool(PRINT, "核实人工开单后已关联的融辉主单，仅在本日、原站状态、费用和插件建议均通过时发起一次客户联首打。"
                  "结果不明只查状态，禁止重复提交。", order_id=_UUID),
    queries._tool(DAY, "查指定开单日的原站寄件清单，每页最多 40 票。融辉、韵达限最近七日。百世按录单日合并子单，返回主单和件数。"
                  "翻页必须带上次 snapshot，清单改变请重新核对。不会写入平台。",
                  day=queries._DAY, page={"type": "integer", "minimum": 1, "maximum": 500},
                  snapshot={"type": "string", "pattern": "^[a-f0-9]{64}$"}),
]
TOOLS[-1]["inputSchema"]["required"].remove("snapshot")
TOOLS[-2]["inputSchema"]["properties"]["platform"]["enum"] = ["ronghui"]
TOOLS.append({**TOOLS[-1], "name": LIST, "description":
              "按最近七日登记日期查本人本客户端的订单进度，每页 40 票。翻页须带上次 snapshot，不返回联系人。"})
# LIST keeps its original two providers and seven-day ownership scope.
TOOLS[-2]["inputSchema"] = {**TOOLS[-2]["inputSchema"], "properties": {
    **TOOLS[-2]["inputSchema"]["properties"], "platform": {"type": "string", "enum": ["ronghui", "yunda", "best"]},
}}


def allowed(name, access, station, live):
    admin = access.for_channel(CONSOLE)
    if not (name in NAMES and admin.allows("business.query") and station.connection_factory):
        return False
    if name not in {LIST, STATUS, CANCEL} and not (station.invocations and station.day_sources and live.business):
        return False
    if name == DAY:
        return True
    if (not admin.allows("waybill.write", read=name in {LIST, STATUS})
            or (name in WRITES and access.for_channel(AGENT).agent_level("plugins.execute") != "direct")):
        return False
    if name == PRINT:
        return bool(printing.allowed(access, printing.WRITE) and station.label_printer_revision
                    and station.label_source_account and live.waybill_connection)
    return True


def _view(row):
    status = row["state"]
    return {"platform": row["platform"], "order_id": row["order_id"], "status": status,
            "day": row["business_day"].isoformat(), "waybill_no": row["waybill_no"],
            "revision": row["revision"], "reason": row.get("reason"),
            "print_executed": True if status == "queued" else None if status in {"printing", "verify_print"} else False,
            "price_accepted": False, "issued_by_agent": False, "paper_confirmed": None, "retry_allowed": False}


async def _shipping_day(name, args, station, live):
    try:
        day = datetime.strptime(args["day"], "%Y-%m-%d").date()
    except ValueError:
        raise ToolProblem("请传入有效的开单日期。") from None
    page = args.get("page", 1)
    best = name == DAY and args["platform"] == "best"
    if (day > native.today() or (not best and native.today() - day >= timedelta(days=7))
            or type(page) is not int or not 1 <= page <= 500 or (page > 1 and "snapshot" not in args)):
        raise ToolProblem("日期不能晚于今天，融辉和韵达仅支持最近七日。翻页须带上次查询的快照。")
    if name == DAY:
        snapshot = await native.snapshot(station, args["platform"], day)
        items = [{"waybill_no": record.number, **record.facts()} for record in snapshot.records]
        if best:
            for item, record in zip(items, snapshot.records):
                item["parcel_count"] = len(record.row["parcels"])
        scope, observed = snapshot.scope, snapshot.observed
    else:
        scope = watch_store.owner(station.plugins.grant)
        observed = datetime.now(native.ZONE)
        watches = await drain_thread(watch_store.list_for_day, station.connection_factory, scope, args["platform"], day)
        items = [_view(watch) for watch in watches]
    key = canonical_sha256([name, scope, args["platform"], args["day"], items])
    if args.get("snapshot", key) != key:
        raise ToolProblem("寄件清单已变化，请从第一页重新核对，勿合并两次清单。")
    start = (page - 1) * 40
    if page > 1 and start >= len(items):
        raise ToolProblem("本页超出本次实际寄件范围。")
    visible = items[start:start + 40]
    if name == DAY:
        actions = await desk.decisions(station.plugins, [{k: v for k, v in item.items() if k not in {"waybill_no", "parcel_count"}}
                                                         for item in visible])
        visible = [{**row, "next": action} for row, action in zip(visible, actions)]
    await desk.access_for(name, station, live)
    return {"status": "read" if items else "no_data", "executed": False, "platform": args["platform"],
            "day": args["day"], "snapshot": key, "page": page, "total": len(items), "returned": len(visible),
            "observed_at": observed.isoformat(), "has_more": start + len(visible) < len(items),
            "items": visible}


def _digests(record, fields, day):
    return native.fingerprint(record.binding.scope.source, day, native.as_draft(record.row, fields))


def _candidates(snapshot, identity_hash, *, before=None):
    matches = []
    for record in snapshot.records:
        try:
            identity, _ = _digests(record, native.FIELDS, snapshot.day)
        except (TypeError, ValueError):
            # A pre-existing number can never represent a newly issued order.
            # A new, unreadable number might be a competing match. Never pick
            # the single readable candidate from a partially hidden batch.
            if before is not None and canonical_sha256(record.number) not in before:
                return None
            continue
        if identity == identity_hash:
            matches.append(record)
    return matches


async def _record(station, row):
    today = native.today()
    snapshot = await native.snapshot(station, row["platform"], row["business_day"])
    if snapshot.scope != row["scope_hash"]:
        return None, "source_changed", snapshot
    matches = _candidates(snapshot, row["identity_hash"], before=set(row["before"]))
    if matches is None:
        return None, "incomplete_candidates", snapshot
    if not matches:
        return None, ("not_observed" if today == snapshot.day and not row["waybill_no"]
                      else "date_or_record_changed"), snapshot
    if len(matches) != 1:
        return None, "ambiguous", snapshot
    record = matches[0]
    if (canonical_sha256(record.number) in row["before"]
            or row["waybill_no"] and record.number != row["waybill_no"]
            or row["account_hash"] and row["account_hash"] != canonical_sha256(record.account)):
        return None, "conflict", snapshot
    if (transport._main_bill(row["platform"], record.number) != record.number
            or record.row.get("status") not in {"pending", "in_transit", "signed"}):
        return None, "unconfirmed", snapshot
    detail = await native.confirm(station, record, snapshot.day)
    try:
        if not all(_digests(r, row["fields"], snapshot.day)[1] == row["evidence_hash"] for r in (record, detail)):
            return None, "details_changed", snapshot
    except (TypeError, ValueError):
        return None, "incomplete_details", snapshot
    if record.facts() != detail.facts():
        return None, "detail_disagreement", snapshot
    return detail, None, snapshot


async def _track(live, target):
    try:
        return await queries.execute("query_tracking", target, business=live.business, principal=live.principal)
    except ToolProblem:
        return {**target, "data_status": "read_failed", "message": "原站轨迹查询失败，未取得当前扫描记录。"}


def _print_ref(row):
    return canonical_sha256([row["owner_hash"], row["order_id"], row["platform"],
                             row["waybill_no"], row["account_hash"]])


def _print_state(result):
    if (result.get("status") == "queued" and result.get("spooler_accepted") is True
            and result.get("platform_log_verified") is True):
        return "queued"
    if result.get("status") == "blocked" and result.get("executed") is False:
        return "held"
    return "verify_print"


async def _recover_print(station, live, row):
    """Repair only the watch from an exact, durable station record. Never send a print request."""
    grant = station.plugins.grant
    if (printing.READ not in grant.tools or row["platform"] != "ronghui" or not live.waybill_connection
            or not station.label_source_account or canonical_sha256(station.label_source_account) != row["account_hash"]):
        return row
    access = await desk.access_for(FOLLOW, station, live)
    if not printing.allowed(access, printing.READ):
        return row
    target = {"platform": row["platform"], "waybill_no": row["waybill_no"]}
    try:
        outcome = await printing.execute(
            printing.READ, target, invocations=station.invocations, principal=live.principal,
            waybill_connection=live.waybill_connection, access=access, label_source_account=station.label_source_account,
            client_id=grant.client_id, order_ref=_print_ref(row))
    except Exception:
        return row
    if any(outcome.get(k) != value for k, value in target.items()):
        return row
    state = _print_state(outcome)
    if state == "verify_print":
        return row
    await desk.access_for(FOLLOW, station, live)
    return await drain_thread(watch_store.transition, station.connection_factory, row, state, "recovered_" + state)


async def _print(station, live, row, record, snapshot):
    factory = station.connection_factory
    access = await desk.access_for(PRINT, station, live)
    if (record.account != station.label_source_account or snapshot.day != native.today()
            or record.facts()["funds"] != "zero"
            or record.row["status"] not in {"pending", "in_transit"}):
        return _view(await drain_thread(watch_store.transition, factory, row, "held", "print_conditions"))
    target = {"platform": "ronghui", "waybill_no": record.number}
    published = await drain_thread(native.publish_exact, live.waybill_connection, record, snapshot.day, snapshot.observed)
    if not (published.get("ok") is True and published["upserted"] == 1 and published["deleted_stale"] == 0
            and published["source"] == "ronghui" and published["target_date"] == snapshot.day.isoformat()):
        raise ToolProblem("未能回读这票寄件资料，未发起打印。")
    # The watch owns a single transition. The station printer also has its
    # own cross-client and cross-entrypoint reservation for this waybill.
    access = await desk.access_for(PRINT, station, live)
    locked = await drain_thread(watch_store.transition, factory, row, "printing", "first_copy_reserved")
    try:
        result = await printing.execute(
            printing.WRITE, target, invocations=station.invocations, principal=live.principal,
            waybill_connection=live.waybill_connection, access=access,
            label_printer_revision=station.label_printer_revision, label_source_account=station.label_source_account,
            client_id=station.plugins.grant.client_id, order_ref=_print_ref(locked))
        state = _print_state(result)
    except Exception:
        state = "verify_print"
    current = await drain_thread(watch_store.transition, factory, locked, state, "first_copy_" + state)
    return _view(current)


async def execute(name, args, station, live):
    if name in (DAY, LIST):
        return await _shipping_day(name, args, station, live)
    order_id, platform = args["order_id"], args["platform"]
    if not re.fullmatch(_UUID["pattern"], order_id) or platform not in station.plugins.grant.platforms:
        raise ToolProblem("订单或平台无效。")
    factory = station.connection_factory
    owner = watch_store.owner(station.plugins.grant)
    row = await drain_thread(watch_store.load, factory, owner, order_id, platform)
    if name == REGISTER:
        day = native.today()
        fields = sorted(args["waybill"])
        digests = native.fingerprint(platform, day, args["waybill"])
        if row:
            if row["evidence_hash"] != digests[1]:
                raise ToolProblem("已登记的订单不能更换资料或开单日。")
            return _view(row)
        snapshot = await native.snapshot(station, platform, day)
        if _candidates(snapshot, digests[0]) or day != native.today():
            raise ToolProblem("已存在相符原单或开单日期已变化，请在人工开单前登记唯一订单。")
        await desk.access_for(name, station, live)
        return _view(await drain_thread(watch_store.register, factory, owner, order_id, platform, snapshot, digests, fields))
    if not row:
        raise ToolProblem("未找到本客户端、本人的订单登记记录。")
    if name == STATUS:
        return _view(row)
    if name == CANCEL:
        await desk.access_for(name, station, live)
        return _view(await drain_thread(watch_store.transition, factory, row, "cancelled", "caller_cancelled"))
    if row["state"] not in {"waiting", "linked"}:
        if name == FOLLOW and row["waybill_no"] and row["state"] != "cancelled":
            if row["state"] in {"printing", "verify_print"}:
                row = await _recover_print(station, live, row)
            tracking = await _track(live, {"platform": platform, "waybill_no": row["waybill_no"]})
            await desk.access_for(name, station, live)
            action = ("check_print" if row["state"] in {"printing", "verify_print"} else
                      "human_funds" if row.get("reason") in {"funds_due", "funds_unknown"} else
                      "human_exception" if row["state"] == "held" or tracking["data_status"] not in {"ok", "no_scans"} else
                      "verify_delivery" if tracking["latest_status"] in {"签收", "已签收", "正常签收"} else "track")
            return {**_view(row), "tracking": tracking, "next": action}
        return _view(row)
    if name == PRINT and (row["state"] != "linked" or platform != "ronghui"):
        raise ToolProblem("请先核准已由人正式开单的唯一融辉主单。")
    record, reason, snapshot = await _record(station, row)
    await desk.access_for(name, station, live)
    if reason == "not_observed":
        return {**_view(row), "reason": reason, "next": "await_human_issue"}
    if reason:
        return _view(await drain_thread(watch_store.transition, factory, row, "held", reason))
    if row["state"] == "waiting":
        row = await drain_thread(watch_store.transition, factory, row, "linked", "independent_detail",
                                 record.number, record.account)
    info = record.facts(printing="not_requested")
    target = {"platform": platform, "waybill_no": record.number}
    tracking = await _track(live, target)
    if info["funds"] != "zero":
        reason = "funds_due" if info["funds"] == "due" else "funds_unknown"
        return {**_view(await drain_thread(watch_store.transition, factory, row, "held", reason)),
                "next": "human_funds", "tracking": tracking}
    decision, = await desk.decisions(station.plugins, [info])
    await desk.access_for(name, station, live)
    permission = station.plugins.grant.tools
    if decision == "first_copy" and (platform != "ronghui" or PRINT not in permission
                                     or record.account != station.label_source_account):
        decision = "human_print"
    if decision == "first_copy" and (tracking.get("data_status") not in {"ok", "no_scans"}
            or (tracking.get("latest_status") not in {"开单", "已开单", "揽件", "已揽件", "揽收", "已揽收"}
                and not (tracking.get("data_status") == "no_scans" and tracking.get("scan_count") == 0
                         and tracking.get("latest_status") is None))
            or any(scan["status"] not in {"开单", "已开单", "揽件", "已揽件", "揽收", "已揽收"}
                   for scan in tracking.get("scans", []))
            or info["shipment"] not in {"pending", "in_transit"}):
        decision = "human_exception"
    if name == PRINT and decision == "first_copy":
        return {**await _print(station, live, row, record, snapshot), "tracking": tracking}
    return {**_view(row), "next": decision, "tracking": tracking}
