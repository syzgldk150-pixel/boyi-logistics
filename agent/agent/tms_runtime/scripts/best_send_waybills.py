"""Read the authorised BEST V5 开单列表. Its page count is parcels, not consignments."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
import json
import re
from time import monotonic

from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.session_best_adapter import BEST_ORIGIN, best_payload
from shared.tracking_numbers import BEST_CHILD_SUFFIX_LENGTH, BEST_MAIN_LENGTHS

LIST_URL = BEST_ORIGIN + "/ltlv5-war/web/subOrder/pageListForScan"
SITE_URL = BEST_ORIGIN + "/ltlv5-war/web/user/getLoginInfoByDomain"
_HEADERS = {
    "Origin": BEST_ORIGIN,
    "Referer": BEST_ORIGIN + "/baseService/traceOrder/showOrderList",
    "X-Requested-With": "XMLHttpRequest",
}
_PAGE_SIZE = 20
_MAX_PARCELS = 20000
_STATES = {
    "SITE_NOT_SEND": "pending",
    "SITE_RETENTION": "pending",
    "SITE_SEND": "in_transit",
    "HUB_ARRIVED": "in_transit",
}


def _check(ok, reason="WAYBILL_SOURCE_INVALID_PAGE"):
    if not ok:
        raise ValueError(reason)


def _current_site(response) -> str:
    # Only keep the current site. The profile and the login response stay in the broker.
    if response.status_code in (401, 403):
        raise TMSAuthStateError("AUTH_REQUIRED", "请重新扫码登录百世快运。")
    _check(response.status_code == 200, "WAYBILL_SOURCE_SCOPE_UNVERIFIED")
    match = re.fullmatch(r"\s*shippingContext\s*\(([\s\S]*)\)\s*;?\s*", response.text)
    _check(match, "WAYBILL_SOURCE_SCOPE_UNVERIFIED")
    try:
        data = json.loads(match[1])
        value = data["siteVo"]["id"]
    except (ValueError, TypeError, KeyError):
        raise ValueError("WAYBILL_SOURCE_SCOPE_UNVERIFIED") from None
    _check(
        type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,19}", str(value)), "WAYBILL_SOURCE_SCOPE_UNVERIFIED"
    )
    return str(value)


def current_site(broker):
    return broker.request_original_page(
        "GET",
        SITE_URL,
        params={"jsonpCallback": "shippingContext"},
        headers=_HEADERS,
        timeout=15,
        request_timeout=(5, 15),
        allow_redirects=False,
        response_consumer=_current_site,
    )


def _page(broker, day, site_id, page, deadline):
    params = {
        "recordTimeStart": day.isoformat() + " 00:00:00",
        "recordTimeEnd": day.isoformat() + " 23:59:59",
        "currentPage": page,
        "pageSize": _PAGE_SIZE,
        "siteId": site_id,
    }
    result = broker.request_original_page(
        "POST",
        LIST_URL,
        json=params,
        headers=_HEADERS,
        timeout=20,
        request_timeout=(5, 15),
        deadline_monotonic=deadline,
        allow_redirects=False,
        response_consumer=best_payload,
    )
    _check(isinstance(result, dict) and str(result.get("code")) == "200")
    block = result.get("pageList")
    _check(isinstance(block, dict))
    count = block.get("count")
    _check(type(count) is int and 0 <= count <= _MAX_PARCELS)
    number, size = block.get("currentPage"), block.get("pageSize")
    _check(type(number) is int and type(size) is int)
    # V5 returns page 0 / size 0 and omits list only for a proven empty first query.
    if count == 0:
        _check(page == 1 and (number, size) in ((0, 0), (1, _PAGE_SIZE)) and block.get("list", []) == [])
        return 0, []
    rows = block.get("list")
    _check(
        (number, size) == (page, _PAGE_SIZE)
        and isinstance(rows, list)
        and 0 < len(rows) == min(_PAGE_SIZE, count - (page - 1) * _PAGE_SIZE)
    )
    return count, [_parcel(row, day, site_id) for row in rows]


def _parcel(row, day, site_id):
    _check(isinstance(row, dict))
    main, sub = row.get("transOrderCode"), row.get("subCode")
    _check(isinstance(main, str) and len(main) in BEST_MAIN_LENGTHS and re.fullmatch("[0-9]+", main))
    _check(
        isinstance(sub, str)
        and sub.startswith(main)
        and re.fullmatch(r"[0-9]{%d}" % BEST_CHILD_SUFFIX_LENGTH, sub[len(main) :])
    )
    _check(type(row.get("siteId")) in (int, str) and str(row["siteId"]) == site_id, "WAYBILL_SOURCE_SCOPE_CHANGED")
    for key in ("id", "transOrderId"):
        _check(type(row.get(key)) in (int, str) and re.fullmatch("[1-9][0-9]*", str(row[key])))
    text = row.get("recordCreatedTime")
    _check(isinstance(text, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", text))
    try:
        recorded = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise ValueError("WAYBILL_SOURCE_DATE_MISMATCH") from None
    _check(recorded.date() == day, "WAYBILL_SOURCE_DATE_MISMATCH")
    status = row.get("subOrderStatus")
    _check(isinstance(status, str) and status in _STATES, "WAYBILL_SOURCE_STATUS_UNVERIFIED")
    return main, str(row["transOrderId"]), sub, str(row["id"]), status


def collect_day(broker, day: date, site_id: str):
    """Refuse overlapping, drifting, cross-site or malformed pages before returning any master."""
    _check(type(day) is date and isinstance(site_id, str) and re.fullmatch("[1-9][0-9]*", site_id))
    deadline = monotonic() + 72
    count, first = _page(broker, day, site_id, 1, deadline)
    rows = list(first)
    for page in range(2, (count + _PAGE_SIZE - 1) // _PAGE_SIZE + 1):
        current, extra = _page(broker, day, site_id, page, deadline)
        _check(current == count, "WAYBILL_SOURCE_SCOPE_CHANGED")
        rows.extend(extra)
    if count > _PAGE_SIZE:
        _check((count, first) == _page(broker, day, site_id, 1, deadline), "WAYBILL_SOURCE_SCOPE_CHANGED")
    _check(
        len(rows) == len({r[2] for r in rows}) == len({r[3] for r in rows}) == count,
        "WAYBILL_SOURCE_NORMALIZATION_LOST_ROWS",
    )
    ids, numbers = {}, {}
    grouped = defaultdict(list)
    for main, master_id, sub, _, status in rows:
        _check(
            ids.setdefault(main, master_id) == master_id and numbers.setdefault(master_id, main) == main,
            "WAYBILL_SOURCE_SCOPE_CHANGED",
        )
        grouped[main].append({"number": sub, "status": status})
    result = []
    for main, parcels in sorted(grouped.items()):
        states = {_STATES[r["status"]] for r in parcels}
        result.append(
            {
                "source": "best",
                "source_record_id": main,
                "waybill_no": main,
                "open_date": day.isoformat(),
                "parcels": sorted(parcels, key=lambda item: item["number"]),
                "quantity_lines": str(len(parcels)),
                "status": next(iter(states)) if len(states) == 1 else "unknown",
            }
        )
    _check(sum(len(r["parcels"]) for r in result) == count, "WAYBILL_SOURCE_NORMALIZATION_LOST_ROWS")
    return result, len(result)
