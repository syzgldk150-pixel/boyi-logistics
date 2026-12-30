"""BEST V5 财务对账 → 预付款. Only the signed-in site's company and its settlement centres."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.session_best_adapter import (
    BEST_MENU_PATH, BEST_ORIGIN, BEST_SITE_CALLBACK, BEST_SITE_PATH, best_payload, best_site_scope,
)
from agent.tms_runtime.session_broker import get_session_broker
from shared.finance.money import to_decimal
from shared.finance.prepayment_detail import movement

_PATHS = {
    "balance": ("余额查询", "/finance/prepayment/balance", "/ltlv5-war/web/balanceAccount/searchBalanceAccount"),
    "detail": ("预付款明细查询（新）", "/finance/prepayment/detailsNew",
               "/ltlv5-war/web/balanceDetailSiteView/searchByCalTimeForDetail"),
}
_COMPANIES = "/ltlv5-war/web/company/searchCompany"
_COLUMNS = {
    "detail": (
        ("tradeName", "往来方"), ("franchiseeCode", "对方账户编号"), ("franchisee", "对方账户"),
        ("priceType", "费用类型"), ("balanceType", "余额类型"), ("balanceBefore", "前余额(元)"),
        ("money", "金额(元)"), ("balanceAfter", "后余额(元)"), ("code", "运单号"),
        ("bSource", "来源"), ("serialNumber", "单据号"), ("settle", "结算中心"),
        ("creatorName", "操作人"), ("createdTime", "生成时间"), ("calTime", "入账时间"), ("remark", "备注"),
    ),
    "balance": (
        ("licensees", "结算中心"), ("franchiseeCode", "加盟商编号"), ("franchisee", "加盟商"),
        ("siteStatus", "网点状态"), ("money", "可用余额"), ("receiveMoney", "应收余额"),
        ("deposit", "押金"), ("orangeBoxDeposit", "橙运箱押金"), ("alertMoney1", "警戒金额"),
        ("alertMoney2", "关闭系统金额"), ("masterOrderQuantity", "主单电子号段余量"),
        ("subOrderQuantity", "子单电子号段余量"), ("createdTime", "开账日期"),
        ("accountType", "类型"), ("payLimit", "派费付款上限"), ("paymentCycle", "付款周期"),
    ),
    "summary": (("priceType", "费用类型"), ("balanceType", "余额类型"), ("count", "笔数"),
                ("income", "收入"), ("expend", "支出"), ("net", "收支差")),
}
_ZONE = ZoneInfo("Asia/Shanghai")


def _require(condition, message="百世预付款查询的返回格式或账号范围有变化，请核对原站。"):
    if not condition:
        raise DirectBusinessError("BEST_BILL_UNVERIFIED", message)


def _json(response):
    best_payload(response)
    return json.loads(response.text, parse_float=str)


def _has_menu(nodes, title, page):
    if not isinstance(nodes, list):
        return False
    for item in nodes:
        data = item.get("data") or {}
        # V5 returns hasAuth=false for every node, including the working pages.
        # Use the authenticated visible menu and independently check each read.
        if (item.get("isLeaf") is True and item.get("value") == title and data.get("webParam3") == page
                and data.get("isEnable") is True and data.get("hide") is False and data.get("isOffLine") is False):
            return True
        if _has_menu(item.get("children"), title, page):
            return True
    return False


def _window(start, end):
    def stamp(day, clock):
        instant = datetime.combine(date.fromisoformat(day), clock, tzinfo=_ZONE)
        return instant.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {"dateStart": stamp(start, time.min), "dateEnd": stamp(end, time.max)}


def _table(action, rows, *, total=None, page=1, size=None, **extra):
    fields = _COLUMNS[action]
    return {
        "columns": [{"field": k, "title": title} for k, title in fields],
        "rows": [{k: r.get(k) for k, _ in fields} for r in rows],
        "total": len(rows) if total is None else total, "page": page, "page_size": size or max(1, len(rows)),
        "footer": {}, **extra,
    }


def _read_page(block, page, size):
    count = block.get("count")
    _require(type(count) is int and count >= 0 and (count == 0 and page == 1 or (page - 1) * size < count))
    _require(type(block.get("currentPage")) is int and type(block.get("pageSize")) is int)
    actual = (block["currentPage"], block["pageSize"])
    _require(actual == (page, size) or (not count and actual == (0, 0)))
    rows = block.get("list", [] if not count else None)
    _require(isinstance(rows, list) and len(rows) == min(size, count - (page - 1) * size))
    _require(all(isinstance(r, dict) and type(r.get("id")) is int and r["id"] > 0 for r in rows))
    _require(len({row["id"] for row in rows}) == len(rows))
    return rows, count


def _balances(post, site, company, path):
    companies = post(_COMPANIES, {"ids": list(path), "pageSize": 150})
    ancestors = companies.get("list")
    _require(isinstance(ancestors, list) and len(ancestors) == companies.get("count") == len(path))
    _require({str(c["id"]) for c in ancestors} == set(path))
    centers = [c for c in ancestors if c.get("grantAbility") is True and c["id"] != company]
    _require(centers, "百世未返回已授权的结算中心。")
    rows, checked = [], []
    for center in centers:
        _require(type(center["id"]) is int and bool(center.get("name")))
        part, count = _read_page(post(_PATHS["balance"][2], {
            "exportFull": False, "licenseesId": center["id"], "franchiseeId": company,
            "currentPage": 1, "pageSize": 30,
        }), 1, 30)
        _require(len(part) == count)
        for item in part:
            _require(item["licenseesId"] == center["id"] and item["franchiseeId"] == company
                     and str(item["siteId"]) == site)
            to_decimal(item["money"])
        checked.append({"center": center["name"], "count": count})
        rows.extend(part)
    return _table("balance", rows, centers=checked)


def _details(post, site, company, query):
    summary = query["action"] == "summary"
    page, size = (1, 300) if summary else (query["page"], query["page_size"])
    body = {
        **_window(query["start"], query["end"]), "companyId": company,
        "creatorId": None, "priceTypeIds": None, "bSource": None, "balanceTypeId": None,
        "franchiseeId": None, "exportFull": False, "sorts": [{"sortKey": "created_time", "sortDir": "desc"}],
    }
    seen, groups, total = set(), {}, None
    net = Decimal(0)
    while True:
        part, count = _read_page(post(_PATHS["detail"][2], {**body, "currentPage": page, "pageSize": size}), page, size)
        _require(total is None or total == count, "百世流水在翻页时发生变化，请重新查询。")
        total = count
        for row in part:
            _require(row["id"] not in seen and str(row["siteId"]) == site and row["franchiseeId"] == company)
            seen.add(row["id"])
            booked = datetime.strptime(row["calTime"], "%Y-%m-%d %H:%M:%S").date().isoformat()
            _require(query["start"] <= booked <= query["end"])
            try:
                amount = movement("best", row)
            except ValueError as exc:
                raise DirectBusinessError("BEST_BILL_UNVERIFIED", "百世流水前后余额与发生金额未能核平，请核对原站。") from exc
            net += amount
            key = (row["priceType"], row["balanceType"])
            _require(all(isinstance(x, str) and x.strip() for x in key))
            bucket = groups.setdefault(key, [0, Decimal(0), Decimal(0)])
            bucket[0] += 1
            bucket[1 if amount >= 0 else 2] += abs(amount)
        if not summary:
            return _table("detail", part, total=count, page=page, size=size)
        _require(count <= 30000, "百世流水超过单次核对上限，请缩短日期范围。")
        if len(seen) == count:
            break
        page += 1
    _require(sum(v[0] for v in groups.values()) == total and sum(v[1] - v[2] for v in groups.values()) == net)
    rows = [{"priceType": name, "balanceType": category, "count": n, "income": str(income),
             "expend": str(expense), "net": str(income - expense)}
            for (name, category), (n, income, expense) in groups.items()]
    return _table("summary", rows, transaction_count=total)


def best_bills(session_profile: str, query: dict[str, Any], *, timeout_sec: int) -> dict[str, Any]:
    broker = get_session_broker(session_profile)
    deadline = monotonic() + timeout_sec
    balance = query["action"] == "balance"
    title, page, _ = _PATHS["balance" if balance else "detail"]
    headers = {"Origin": BEST_ORIGIN, "Referer": BEST_ORIGIN + page, "X-Requested-With": "XMLHttpRequest"}

    def read(method, path, consumer, **kw):
        return broker.request_original_page(
            method, BEST_ORIGIN + path, headers=headers, timeout=timeout_sec, deadline_monotonic=deadline,
            request_timeout=(5, 18), allow_redirects=False, response_consumer=consumer, **kw,
        )

    def scope():
        return read("GET", BEST_SITE_PATH, lambda r: best_site_scope(r, require_company=True),
                    params={"jsonpCallback": BEST_SITE_CALLBACK})

    def post(path, body):
        return read("POST", path, _json, json=body)["pageList"]

    menu = read("GET", BEST_MENU_PATH, best_payload)["vo"]["menuTreeNode"]["children"]
    _require(_has_menu(menu, title, page), "当前百世账号未显示已核实的预付款菜单，请核对权限或页面版本。")
    identity = scope()
    result = _balances(post, *identity) if balance else _details(post, identity[0], identity[1], query)
    _require(scope() == identity, "百世查询期间登录网点发生变化，请重新核对。")
    return result
