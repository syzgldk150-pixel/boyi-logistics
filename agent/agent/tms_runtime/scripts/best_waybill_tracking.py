"""Read a single BEST V5 waybill or parcel under the managed BEST account."""

from __future__ import annotations

from datetime import datetime
import re
from time import monotonic
from typing import Any

import requests

from agent.tms_runtime.account_contracts import require_session_profile
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.session_best_adapter import BEST_ORIGIN, best_payload
from agent.tms_runtime.session_broker import get_session_broker
from agent.tracking_number_validation import validate_tracking_number
from shared.tracking_numbers import BEST_CHILD_LENGTH, BEST_CHILD_SUFFIX_LENGTH

TRACE_URL = BEST_ORIGIN + "/ltlv5-war/web/transOrder/searchTransOrderTrace"
SITE_URL = BEST_ORIGIN + "/ltlv5-war/web/site/getSiteWithParentInfo"
_HEADERS = {"Origin": BEST_ORIGIN, "Referer": BEST_ORIGIN + "/", "X-Requested-With": "XMLHttpRequest"}


class BestTrackingError(ValueError):
    """A safe, local explanation. Never include the upstream payload."""


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise BestTrackingError("百世快运返回的运单字段格式异常。")
    return str(value).strip()


def _waybill_stub(order: dict[str, Any]) -> dict[str, str]:
    fields = {
        "waybill_no": "code", "send_site": "sendSiteName", "disp_site": "dispSiteName",
        "recipient_name": "acceptPerson", "recipient_phone": "acceptPhone", "recipient_address": "acceptAddress",
        "goods_name": "cargo", "package_type": "pack", "delivery_method": "serviceMode",
        "payment_type": "paymentType", "to_pay_amount": "paymentFee",
        # BEST V5 labels weight as 计费重量. actualWeight remains the physical weight.
        "billable_weight": "weight",
    }
    stub = {key: value for key, source in fields.items() if (value := _text(order.get(source)))}
    for key, source, unit in (("pieces", "amount", "件"), ("weight", "actualWeight", "kg"), ("volume", "cubic", "m³")):
        if value := _text(order.get(source)):
            stub[key] = f"{value} {unit}"
    return stub


_SITE_PHONE = re.compile(
    r"(1[3-9][0-9]{9}|0[0-9]{2,3}-?[0-9]{7,8}|[48]00-?[0-9]{3}-?[0-9]{4}|95[0-9]{3,10})"
    r"(?:-([0-9]{1,6}))?"
)


def _site_phones(site: dict[str, Any]) -> str:
    """V5 网点联系电话 lists internetPhone, phone and salePhone, sometimes sharing one prefix."""
    phones = {}
    for key in ("internetPhone", "phone", "salePhone"):
        value = site.get(key)
        if not isinstance(value, str) or len(value) > 128:
            continue
        prefix = ""
        for part in re.split(r"[,，、;；]", value):
            phone = part.strip()
            match = _SITE_PHONE.fullmatch(phone)
            if not match and prefix and re.fullmatch(r"[0-9]{1,8}", phone):
                match = _SITE_PHONE.fullmatch(prefix + phone)
            prefix = ""
            if not match:
                continue
            base, extension = match.groups()
            if extension:
                prefix = base + "-"
            elif base.startswith("0") and "-" in base:
                prefix = base.partition("-")[0] + "-"
            phones.setdefault((base.replace("-", ""), extension), f"{base} 转 {extension}" if extension else base)
    return "、".join(phones.values())


def _read_site(broker: Any, site_id: int | str, timeout: float) -> tuple[dict[str, Any], str]:
    try:
        payload = broker.request_original_page(
            "POST", SITE_URL, data={"siteId": site_id}, headers=_HEADERS,
            timeout=timeout, request_timeout=(min(3, timeout), timeout), allow_redirects=False,
            response_consumer=best_payload,
        )
    except TMSAuthStateError as exc:
        if exc.code != "AUTH_UNAVAILABLE":
            raise
        return {}, "网点接口暂不可用或响应异常"
    except (TimeoutError, requests.Timeout):
        return {}, "查询超时"
    except requests.RequestException:
        return {}, "网点查询连接失败"
    site = payload.get("vo")
    if not isinstance(site, dict):
        return {}, "网点详情缺失或格式异常"
    return site, ""


def _add_site_phones(broker: Any, order: dict[str, Any] | None, result: dict[str, Any],
                     routes: list[tuple[dict[str, str], dict[str, Any]]]) -> None:
    """Resolve only sites displayed by the bot. Share one lookup per ID within this waybill."""
    cache = {}
    deadline = monotonic() + 15

    def lookup(source, prefix):
        site_id = source.get(prefix + "Id")
        code, name = source.get(prefix + "Code"), source.get(prefix + "Name")
        key = str(site_id)
        if (not re.fullmatch(r"[1-9][0-9]{0,17}", key) or not isinstance(code, str) or not code.strip()
                or not isinstance(name, str) or not name.strip()):
            return "", "运单缺少派送网点标识" if prefix == "dispSite" else "缺少网点标识"
        if key not in cache:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return "", "网点查询超时"
            cache[key] = _read_site(broker, site_id, min(8, remaining))
        site, error = cache[key]
        if error:
            return "", error
        if str(site.get("id")) != key or site.get("code") != code or site.get("name") != name:
            return "", "网点信息与运单不一致"
        phones = _site_phones(site)
        if phones:
            return phones, ""
        if any(site.get(k) not in (None, "") for k in ("internetPhone", "phone", "salePhone")):
            return "", "号码已脱敏或格式异常"
        return "", "无数据"

    if order is not None and "waybill_stub" in result:
        phone, notice = lookup(order, "dispSite")
        if phone:
            result["waybill_stub"]["disp_site_phone"] = phone
        else:
            result["disp_site_phone_notice"] = notice
    if not routes:
        return
    displayed_times = {routes[0][0]["scan_time"], routes[-1][0]["scan_time"]}
    for row, scan in routes:
        if row["scan_time"] not in displayed_times:
            continue
        contacts = []
        for prefix in _route_sites(scan):
            phone, notice = lookup(scan, prefix)
            contacts.append(f"{_text(scan[prefix + 'Name'])}:{phone or notice}")
        row["contact"] = "\n".join(dict.fromkeys(contacts))


def _route_sites(scan: dict[str, Any]) -> tuple[str, ...]:
    """Same source fields for the bracketed route labels and their phone numbers."""
    if _text(scan.get("scanTypeName")) in ("发件", "到件") and _text(scan.get("siteName")):
        return ("scanSite", "site")
    return ("scanSite",)


def _route(scan: dict[str, Any]) -> dict[str, str]:
    when = _text(scan.get("scanDate"))
    station = _text(scan.get("scanSiteName"))
    kind = _text(scan.get("scanTypeName"))
    if not station or not kind:
        raise BestTrackingError("百世快运扫描记录缺少网点或扫描类型。")
    try:
        datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise BestTrackingError("百世快运扫描时间缺失或格式异常。") from None
    description = f"【{station}】{kind}"
    if "site" in _route_sites(scan):
        other = _text(scan["siteName"])
        if kind == "发件":
            description = f"【{station}】发往【{other}】"
        else:
            description += f"，上一站【{other}】"
    return {"scan_time": when, "scan_station": station, "scan_type": kind, "status": kind, "description": description}


def build_tracking_result(payload: dict[str, Any], number: str, *, site_broker: Any = None) -> dict[str, Any]:
    """Only voList=[] is a confirmed miss. A parcel has scans but no order details."""
    items = payload.get("voList")
    if not isinstance(items, list):
        raise BestTrackingError("百世快运未返回有效的运单列表。")
    result = {"ok": True, "type": "best", "tracking_number": number, "found": bool(items),
              "route_rows": [], "child_detail_rows": []}
    if not items:
        return {**result, "summary": {"route_count": 0, "status": "无数据"}}
    if len(items) != 1 or not isinstance(items[0], dict) or items[0].get("code") != number:
        raise BestTrackingError("百世快运返回的单号不匹配或不唯一，未采用查询结果。")
    item = items[0]
    main = number[:-BEST_CHILD_SUFFIX_LENGTH] if len(number) == BEST_CHILD_LENGTH else number
    order = item.get("transOrderVo")
    if number == main or order is not None:
        if not isinstance(order, dict) or order.get("code") != main:
            raise BestTrackingError("百世快运主单详情缺失或单号不匹配。")
    children = []
    if number == main:
        result["waybill_stub"] = _waybill_stub(order)
        children = order.get("subCodeList", [])
        if (not isinstance(children, list) or any(
            not isinstance(code, str) or not code.startswith(main)
            or len(code) != len(main) + BEST_CHILD_SUFFIX_LENGTH or not code.isascii() or not code.isdigit()
            for code in children
        ) or len(set(children)) != len(children)):
            raise BestTrackingError("百世快运子单列表不完整、重复或与主单不符。")

    scans = item.get("scanList")
    if not isinstance(scans, list):
        raise BestTrackingError("百世快运未返回有效的扫描列表。")
    route_sources = []
    by_child = {code: [] for code in children}
    for scan in scans:
        if not isinstance(scan, dict) or scan.get("code") != main:
            raise BestTrackingError("百世快运扫描记录的主单号缺失或不匹配。")
        scanned = scan.get("scanCode")
        if scanned == number:
            route_sources.append((_route(scan), scan))
        elif isinstance(scanned, str) and scanned in by_child:
            by_child[scanned].append(_route(scan))
        elif (number == main and type(scan.get("codeTypeId")) is int and scan["codeTypeId"] == 72
              and isinstance(scanned, str) and re.fullmatch(r"[A-Z]{1,4}[0-9]{6,20}", scanned)
              and scanned == scan.get("podCode") == order.get("podCode")):
            # A receipt barcode can have its own transport scans interleaved with the shipment.
            # They are not movements of the consignment or a child parcel.
            continue
        else:
            raise BestTrackingError("百世快运扫描条码不属于本次查询，未采用查询结果。")

    route_sources.sort(key=lambda pair: pair[0]["scan_time"], reverse=True)
    if site_broker is not None:
        _add_site_phones(site_broker, order, result, route_sources)
    routes = [row for row, _ in route_sources]
    latest_time = routes[0]["scan_time"] if routes else ""
    latest = [row for row in routes if row["scan_time"] == latest_time]
    status = _text(order.get("stateName")) if number == main else ""
    status = status or "、".join(dict.fromkeys(row["scan_type"] for row in latest))
    # Keep simultaneous last scans visible instead of choosing an arbitrary one.
    child_rows = []
    for code, rows in by_child.items():
        if not rows:
            child_rows.append({"child_waybill_no": code})
            continue
        last_time = max(row["scan_time"] for row in rows)
        child_rows.extend({"child_waybill_no": code, **row} for row in rows if row["scan_time"] == last_time)
    return {
        **result, "route_rows": routes, "child_detail_rows": child_rows, "status": status,
        "summary": {"route_count": len(routes), "status": status, "latest_time": latest_time,
                    "latest_description": "；".join(dict.fromkeys(row["description"] for row in latest))},
    }


def _failure(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message, "message": message}


def run_once(params: dict[str, Any]) -> dict[str, Any]:
    checked = validate_tracking_number(params.get("tracking_number"), provider_hint="best")
    if not checked.ok:
        return {**_failure(checked.error), "error_code": checked.error_code}
    profile = require_session_profile(params)
    if not profile.startswith("best_"):
        raise TMSAuthStateError("ACCOUNT_BINDING_INVALID", "百世快运的业务账号会话不匹配。")
    try:
        broker = get_session_broker(profile)
        payload = broker.request_original_page(
            "POST", TRACE_URL, json={"codeList": [checked.tracking_number]},
            headers=_HEADERS,
            timeout=15, request_timeout=(5, 15), allow_redirects=False, response_consumer=best_payload,
        )
        return build_tracking_result(payload, checked.tracking_number,
                                     site_broker=broker if params.get("include_site_phones") is True else None)
    except TMSAuthStateError as exc:
        if exc.code in {"AUTH_REQUIRED", "AUTH_PENDING_CODE"}:
            raise TMSAuthStateError(exc.code, "请在后台业务账号中用微信扫码登录百世快运，再重新查询。") from None
        if exc.code == "AUTH_UNAVAILABLE":
            return _failure("百世快运查单接口暂不可用或响应异常，请稍后重试。")
        raise
    except (TimeoutError, requests.Timeout):
        return _failure("百世快运查单超时，请稍后重试。")
    except requests.RequestException:
        return _failure("百世快运查单连接失败，请稍后重试。")
    except BestTrackingError as exc:
        return _failure(str(exc))
