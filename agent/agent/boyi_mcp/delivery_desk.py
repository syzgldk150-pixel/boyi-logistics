"""A complete published duty list, then one independently revalidated delivery at a time."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from functools import partial
import re

from agent import driver_worker
from agent.boyi_mcp import (
    ToolProblem, delivery, delivery_flow, desk, fulfillment, fulfillment_archive, fulfillment_print, queries,
)
from shared import driver_dispatch as jobs
from shared.async_work import drain_thread
from shared.automation_project_authorization import canonical_sha256
from shared.identity_permissions import AGENT

DAY = "review_delivery_day"
INSPECT = "inspect_delivery_case"
PROCESS = "process_delivery_case"
NAMES = frozenset({DAY, INSPECT, PROCESS})
DEPENDENCIES = {
    DAY: {delivery.INSPECT}, INSPECT: {DAY, fulfillment.SCANS, fulfillment.EVIDENCE},
    PROCESS: {INSPECT, delivery.PROCESS},
}
_REF = {"type": "string", "pattern": delivery._REF, "minLength": 64, "maxLength": 64}
_CASE = {"waybill_no": {"type": "string", "pattern": delivery._NUMBER}, "case_ref": _REF}
TOOLS = [
    queries._tool(DAY, "读取今日已完整发布的融辉应签表，分页整理派送、资金与凭证待办。"
                  "具备签收联任务查看权限时同时显示打印状态。清单不能作为原站签收证据，翻页须带同次 snapshot。", day=queries._DAY,
                  page={"type": "integer", "minimum": 1, "maximum": 500}, snapshot=_REF),
    queries._tool(INSPECT, "只读核对当日单票任务、司机凭证、原站到货件数、放货和签收回单状态。"
                  "使用 review_delivery_day 返回的本票 case_ref。", **_CASE),
    queries._tool(PROCESS, "按当前应签记录和真实交付凭证处理一票。无回单只签收，需回单须另有签收归档授权。"
                  "已有有效签收仅核对或归档。费用、异常、疑似重复和结果不明交人工。", **_CASE),
]
TOOLS[0]["inputSchema"]["required"].remove("snapshot")
for spec in TOOLS:
    spec["inputSchema"]["properties"]["platform"]["enum"] = ["ronghui"]


def allowed(name, access, station):
    return bool(name in NAMES and station.invocations and station.connection_factory
                and delivery.allowed(access, delivery.INSPECT)
                and (name != PROCESS or (delivery.allowed(access, delivery.PROCESS)
                     and access.for_channel(AGENT).agent_level("plugins.execute") == "direct")))


def _funds(row):
    values = [jobs.numeric_text(row[k]) for k in ("pay", "cod")]
    if any(v is not None and not Decimal(v).is_zero() for v in values):
        return "due"
    return "zero" if row["moneyStatus"] == "ready" and None not in values else "unknown"


def _local(row, meta, automatic):
    number = row["no"]
    if not re.fullmatch(r"[A-Za-z0-9]{4,40}", number):
        raise ToolProblem("当日应签记录含无法核实的主单号。")
    proof = row["proofState"] if row["hasProof"] else "no_linked_proof"
    if proof not in {"ready", "signed", "no_linked_proof"}:
        proof = "unknown"
    if (not re.fullmatch(delivery._NUMBER, number) or not row["driverId"] or not row["published"]
            or row["claimedDay"] != meta["day"] or row["signClass"] not in {"due", "exempt"}
            or any(row[k] for k in ("issue", "handover", "reviewReason", "detailError", "partialClaim",
                                    "abnormalSign", "outsideReview", "later", "retakeReason"))
            or (not automatic and proof == "ready") or (proof == "ready" and row["signed"])
            or (row["hasProof"] and row["receipt"] is not row["hasReceipt"])):
        proof = "blocked"
    facts = {"platform": "ronghui", "kind": "delivery", "funds": _funds(row),
             "complete": jobs.complete(row), "released": None, "proof": proof, "original": row["hasReceipt"],
             "receipt": "yes" if row["receipt"] is True else "no" if row["receipt"] is False else "unknown",
             "archive": "not_checked"}
    reference = canonical_sha256([meta["day"], meta["at"], number, row["version"], row["driverId"],
                                  row["proofId"], row["proofState"], row["arrived"], row["total"], facts])
    state = row.get("print")
    return {"waybill_no": number, "case_ref": reference, "assigned": bool(row["driverId"]), **facts,
            "driver_print_state": ("none" if state == "" else state if state in fulfillment_print.STATES else "unknown")}


def _sheet(factory, number=None):
    now = datetime.now(jobs.ZONE)
    with driver_worker.transaction(factory) as cur:
        publication = jobs.load_publication(cur, now)
        meta, published = publication
        if meta["state"] != "ready" or not meta["at"] or meta["day"] != now.date().isoformat():
            raise ToolProblem("今日应签尚未完整发布，不能以旧表或空表代替。")
        automatic = jobs.settings(cur)["automatic"]
        rows = jobs.rows(cur, publication=publication, now=now, desk=not number, numbers=[number] if number else ())
    expected = {number} & published.keys() if number else published.keys()
    selected = [row for row in rows if row["no"] in expected and row["published"]]
    if len(selected) != len(expected) or {row["no"] for row in selected} != expected or len(selected) > 20000:
        raise ToolProblem("应签清单与任务行数、单号不一致或超出核对范围。")
    return meta, [_local(row, meta, automatic) for row in selected]


def _facts(entry):
    return {k: v for k, v in entry.items() if k not in {"waybill_no", "case_ref", "assigned", "driver_print_state"}}


async def _day(args, station, live):
    meta, items = await drain_thread(_sheet, station.connection_factory)
    page = args.get("page", 1)
    show_print = fulfillment.INSPECT in station.plugins.grant.tools
    if not show_print:
        items = [{key: value for key, value in item.items() if key != "driver_print_state"} for item in items]
    key = canonical_sha256([meta["day"], meta["at"], items])
    start = (page - 1) * 40
    if (args["day"] != meta["day"] or type(page) is not int or not 1 <= page <= 500
            or page > 1 and (not args.get("snapshot") or start >= len(items))
            or args.get("snapshot", key) != key):
        raise ToolProblem("仅核对当日有效清单，翻页须带原快照，清单变化后请重新读取。")
    visible = items[start:start + 40]
    actions = await desk.decisions(station.plugins, [_facts(item) for item in visible])
    access = await desk.access_for(DAY, station, live)
    if show_print and not fulfillment.allowed(access, fulfillment.INSPECT):
        raise ToolProblem("签收联任务查看权限已变化，请重新读取当日清单。")
    return {"platform": "ronghui", "day": meta["day"], "published_at": meta["at"], "snapshot": key,
            "status": "read" if items else "no_data", "executed": False, "page": page, "total": len(items),
            "returned": len(visible), "has_more": start + len(visible) < len(items),
            "items": [{**item, "next": action} for item, action in zip(visible, actions)]}


async def _current(station, args):
    _, rows = await drain_thread(_sheet, station.connection_factory, args["waybill_no"])
    if len(rows) != 1 or rows[0]["case_ref"] != args["case_ref"]:
        raise ToolProblem("应签表、凭证、司机归属或任务状态已变化，请重新读取今日清单。")
    return rows[0]


def _services(station, live, access):
    return dict(connection_factory=station.connection_factory, invocations=station.invocations,
                access=access, principal=live.principal)


async def _audit(args, station, live, access, facts):
    """Return only actions justified by host evidence, independent of the plugin's suggestion."""
    no = args["waybill_no"]
    target = {"platform": "ronghui", "waybill_no": no}
    db = partial(driver_worker.transaction, station.connection_factory)
    common = _services(station, live, access)
    ready = facts["proof"] == "ready"
    signed = facts["proof"] == "signed"
    if (not (ready or signed) or facts["funds"] != "zero" or facts["complete"] is not True
            or facts["receipt"] == "unknown"):
        return None, None
    receipt = facts["receipt"] == "yes"
    record = await drain_thread(delivery._read, db, no)
    if (not record or record["state"] != facts["proof"] or bool(record["has_receipt"]) != receipt
            or bool(record["sign_verified"]) != signed or bool(record["receipt_verified"]) != (signed and receipt)):
        facts.update(proof="blocked")
        return None, None
    reference = delivery._reference(record)
    scans = await fulfillment.execute(fulfillment.SCANS, target, **common)
    facts.update(released=scans["released"], complete=scans["arrival_complete"])
    if (scans["counts_consistent"] is not True or facts["complete"] is not True
            or scans["platform_signed_scan"] is not signed or scans["receipt_required"] is not receipt
            or scans["released"] is not True):
        facts.update(proof="blocked")
        return None, None
    evidence = await fulfillment.execute(fulfillment.EVIDENCE, target, **common)
    if (evidence.get("original_digests_and_barcodes_checked") is not True
            or evidence.get("proof_state") != record["state"] or evidence.get("receipt_required") is not receipt
            or evidence.get("platform_signed_scan") is not signed
            or evidence.get("platform_sign_photo_confirmed") is not signed
            or evidence.get("platform_delivery_receipt_confirmed") is not (signed if receipt else None)):
        facts.update(proof="blocked")
        return None, None
    if not receipt:
        return ("sign", reference) if ready else ("verified", None)
    grant, store = station.plugins.grant, station.receipt_archive_store
    if not store or fulfillment.ARCHIVE_INSPECT not in grant.tools or not fulfillment.allowed(access, fulfillment.ARCHIVE_INSPECT):
        facts.update(archive="blocked")
        return None, None
    if ready:
        return "sign_and_archive", reference
    saved = await fulfillment_archive.inspect(db, station.invocations, store, no, proof_ref=reference)
    if saved["status"] == "archived" and saved.get("archive_confirmed") is True:
        facts.update(archive="archived")
        return "verified", None
    if saved["status"] == "ready" and re.fullmatch(delivery._REF, saved["archive_ref"]):
        facts.update(archive="ready")
        return "archive", saved["archive_ref"]
    facts.update(archive="unknown")
    return None, None


async def execute(name, args, station, live):
    if args["platform"] != "ronghui" or name not in NAMES:
        raise ToolProblem("仅限融辉当日已发布应签任务。")
    if name == DAY:
        return await _day(args, station, live)
    access = await desk.access_for(name, station, live)
    entry = await _current(station, args)
    facts = _facts(entry)
    try:
        safe_action, reference = await _audit(args, station, live, access, facts)
    except ToolProblem:
        raise
    except Exception:
        raise ToolProblem("无法核实当日交付证据，未发起操作。") from None
    decision, = await desk.decisions(station.plugins, [facts])
    await _current(station, args)
    access = await desk.access_for(name, station, live)
    target = {"platform": "ronghui", "waybill_no": args["waybill_no"]}
    summary = {**target, **facts, "status": "read", "executed": False, "retry_allowed": False,
               "case_ref": entry["case_ref"], "next": decision}
    if not safe_action or decision != safe_action:
        if decision in {"sign", "sign_and_archive", "verified", "archive", "inspect_delivery"}:
            summary["next"] = "human_exception"
        return {**summary, "status": "blocked"}
    if decision == "verified":
        return {**summary, "status": "verified"}
    dependencies = {"sign": delivery.PROCESS, "sign_and_archive": delivery_flow.NAME, "archive": fulfillment.ARCHIVE}
    required = dependencies[decision]
    if required not in station.plugins.grant.tools:
        return {**summary, "status": "blocked", "next": "human_exception"}
    if name == INSPECT:
        return summary
    from agent.boyi_mcp import extended
    if not extended.allowed(required, access, station, live) and required != delivery.PROCESS:
        return {**summary, "status": "blocked", "next": "human_exception"}
    common = _services(station, live, access)
    result = {**summary, "status": "unknown", "executed": None, "next": "human_exception"}
    try:
        if decision == "sign_and_archive":
            outcome = await delivery_flow.execute({**target, "proof_ref": reference}, station, live)
        elif decision == "sign":
            outcome = await delivery.execute(delivery.PROCESS, {**target, "proof_ref": reference}, **common)
        else:
            outcome = await fulfillment.execute(fulfillment.ARCHIVE, {**target, "archive_ref": reference},
                                                receipt_archive_store=station.receipt_archive_store, **common)
        if outcome.get("status") == "blocked" and outcome.get("executed") is False:
            return {**result, "status": "blocked", "executed": False}
        if outcome.get("executed") is not True:
            return result
        if decision == "sign_and_archive" and outcome.get("delivery") == "verified":
            if outcome.get("status") == "verified" and outcome.get("archive") == "archived":
                return {**summary, "executed": True, "status": "verified", "proof": "signed", "archive": "archived",
                        "next": "verified"}
            return {**summary, "executed": True, "status": "partial", "proof": "signed",
                    "archive": "unknown", "next": "review_receipt"}
        if (decision == "sign" and outcome.get("status") == "verified"
                and outcome.get("sign_verified") is True and outcome.get("has_receipt_photo") is False):
            return {**summary, "status": "verified", "executed": True, "proof": "signed", "next": "verified"}
        if (decision == "archive" and outcome.get("status") == "archived"
                and outcome.get("archive_confirmed") is True and outcome.get("waybill_no") == target["waybill_no"]):
            return {**summary, "status": "verified", "executed": True, "archive": "archived", "next": "verified"}
    except Exception:
        pass
    return result
