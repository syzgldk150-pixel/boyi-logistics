"""Review one selected original record. No login, tab navigation or business submissions."""
from __future__ import annotations

from agent.boyi_mcp import transport
from scripts import boyi_mcp_client as browser, boyi_mcp_daily as daily
from scripts.boyi_mcp_orders import PLATFORMS, _require

CONTACT = "review_waybill_contact"
BEST = "review_best_delivery"
_PAGE = {"type": "integer", "minimum": 1, "maximum": 2147483647}
_BILL = transport._BILL
_CONTACT = transport._object({
    "receiver_name": {"type": "string", "minLength": 2, "maxLength": 32, "pattern": r"^[\u3400-\u9fffA-Za-z·. -]+$"},
    "receiver_phone": {"type": "string", "minLength": 11, "maxLength": 11, "pattern": "^1[3-9][0-9]{9}$"},
}, ("receiver_name", "receiver_phone"))
_BEST = ("scan", "sign", "receipt")


def contacts(client):
    return sorted(p for p in PLATFORMS if client.supports("precheck_waybill_update", p)
                  and client.supports("query_tracking", p))


def best(client):
    return client.supports("verify_best_issued_order", "best") and client.supports("query_tracking", "best")


def catalog(client):
    available = contacts(client)
    if available:
        fields = {"platform": {"type": "string", "enum": available}, "waybill_no": _BILL, "page_id": _PAGE,
                  "before": _CONTACT, "after": _CONTACT}
        yield CONTACT, ("只读对照原站已打开的唯一运单。更正收件人姓名或手机时填写修改前后的两项资料，"
                        "仅允许一项不同。只核对当前可见内容，不编辑、保存或确认收费。"), transport._object(fields, fields)
    if best(client):
        pages = {**transport._object(dict.fromkeys(_BEST, _PAGE)), "minProperties": 1}
        yield BEST, ("核对一张百世主单的轨迹和指定的 V5 查询页。pages 分别指定已打开且结果为空的 scan 扫描、"
                     "sign 签收、receipt 回单页签编号，至少一项。每页仅查一次，不登记、签收或上传。"), transport._object(
                         {"waybill_no": _BILL, "pages": pages}, ("waybill_no", "pages"))


async def contact(local, client, chrome, *, page_id, platform, waybill_no, before, after):
    _require(chrome and platform in contacts(client) and transport._main_bill(platform, waybill_no) == waybill_no)
    args = {"platform": platform, "purpose": "amend", "mode": "check_amendment",
            "waybill_no": waybill_no, "before": before, "after": after}
    result = await browser.run_page_step(local, chrome, page_id=page_id, tool="prepare_waybill_lookup", arguments=args)
    return {**result, "platform": platform, "waybill_no": waybill_no, "submitted": False,
            "saved_on_platform": None, "price_impact_checked": False, "retry_allowed": False,
            "notice": "仅核对当前可见记录。无法证明改动已保存或不影响费用，请本人核对原站。"}


def _observe(purpose, result):
    """Distinguish a matched row from complete, internally consistent evidence."""
    if purpose == "scan":
        return result["status"] == "scans_matched"
    facts = result.get("visible_facts")
    if result["status"] != "row_matched" or not facts or None in facts.values():
        return False
    if purpose == "receipt":
        return facts["sheets"] > 0 and facts["state"] in {"已返单", "已返回", "已收回", "已签收", "审核通过", "已上传", "已寄出"}
    total = facts["registered"]
    matched = total == facts["signed"] + facts["unsigned"] and total > 0
    result["counts_consistent"] = matched
    return (matched and facts["state"] in {"已签收", "签收", "正常签收"} and facts["unsigned"] == 0)


async def best_delivery(local, client, chrome, *, waybill_no, pages):
    _require(chrome and best(client) and transport._main_bill("best", waybill_no) == waybill_no
             and len(set(pages.values())) == len(pages) and pages and pages.keys() <= set(_BEST))
    track = await daily._tracking(client, "best", waybill_no)
    observations, review = {}, []
    for purpose in _BEST:
        if purpose not in pages:
            continue
        result = {"status": "not_started", "submitted": False, "retry_allowed": False}
        if track["status"] in {"ok", "no_scans"}:
            try:
                await client.load()
                _require(best(client))
            except Exception:
                result["status"] = "access_unavailable"
            else:
                result = await browser.run_page_step(
                    local, chrome, page_id=pages[purpose], tool="prepare_waybill_lookup",
                    arguments={"platform": "best", "mode": "locate", "purpose": purpose, "waybill_no": waybill_no})
        observations[purpose] = result
        if not _observe(purpose, result):
            review.append(purpose)
    if track["status"] != "ok":
        review.append("tracking")
    elif "sign" in pages and "sign" not in review and track["latest_status"] not in {"签收", "已签收", "正常签收"}:
        review.append("check_tracking_and_sign")
    return {"platform": "best", "waybill_no": waybill_no, "tracking": track,
            "status": "needs_review" if review else "observed", "pages": observations, "review": review,
            "complete": False, "submitted": False, "retry_allowed": False,
            "notice": "仅核对本次指定页面的可见记录。页内扫描数不代表全部扫描，显示的签收或回单状态不能替代交付凭证。"}
