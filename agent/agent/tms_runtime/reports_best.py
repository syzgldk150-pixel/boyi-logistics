"""Read the signed-in BEST V5 business lists without forwarding browser actions."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import re

from agent.tms_runtime import best_site_views
from agent.tms_runtime.best_embedded import BOARDS, Board, read_board
from agent.tms_runtime.best_prepay_bills import _json, _window
from agent.tms_runtime.best_report_catalog import FORMS
from agent.tms_runtime import tracking_reports as tracking
from agent.tms_runtime.report_table import Report, require, table
from agent.tms_runtime.session_best_adapter import (
    BEST_MENU_PATH, BEST_ORIGIN, BEST_SITE_CALLBACK, BEST_SITE_PATH, best_notice_user, best_payload, best_site_scope,
)
from agent.tms_runtime.session_broker import get_session_broker
from shared.platform_reports import PAGE_SIZE, ZONE


@dataclass(frozen=True, kw_only=True)
class Form(Report):
    path: str
    route: str
    columns: tuple
    method: str = "POST"
    kind: str = "page"
    paging: str = "currentPage"
    unpaged: bool = False
    constants: tuple = ()
    bind: tuple = ()
    nulls: str = ""
    blank: str = ""
    lists: str = ""
    sort: tuple = ()
    start: str = ""
    end: str = ""
    utc: bool = False
    range_array: str = ""
    check_site: str = ""

    def payload(self, query, identity):
        site, company, _ = identity
        values = {"site": int(site), "company": company, "siteList": [int(site)], "siteTexts": [site]}
        args = {**dict.fromkeys(self.blank.split(), ""), **dict.fromkeys(self.nulls.split())}
        args.update({k: [] for k in self.lists.split()})
        args.update({k: list(v) if isinstance(v, tuple) else v for k, v in self.constants})
        args.update({key: values[source] for key, source in self.bind})
        if self.sort:
            args["sorts"] = [{"sortKey": k, "sortDir": direction} for k, direction in self.sort]
        if self.kind == "scan":
            args["checkDate"] = datetime.now(ZONE).strftime("%Y-%m-%d %H:%M:%S")
        elif not self.unpaged:
            args.update(dict.fromkeys(self.paging.split(), query["page"]))
            args["pageSize"] = PAGE_SIZE
        if self.start:
            first, last = query["date_from"], query["date_to"]
            stamps = _window(first, last)
            args[self.start] = stamps["dateStart"] if self.utc else first + " 00:00:00"
            args[self.end] = stamps["dateEnd"] if self.utc else last + " 23:59:59"
            if self.route == "/ltlv5-war/web/scan/searchArrScanForecast":
                args.update(startForecastTime=args[self.start], endForecastTime=args[self.end])
            if self.range_array:
                args[self.range_array] = [stamps["dateStart"], stamps["dateEnd"]]
        return args


REPORTS = tuple(Form(**item) for item in FORMS) + BOARDS + best_site_views.VIEWS + (tracking.BEST,)


def _menus(nodes, parents=()):
    require(isinstance(nodes, list))
    for item in nodes:
        require(isinstance(item, dict))
        data = item.get("data") or {}
        require(isinstance(data, dict))
        path = (*parents, str(item.get("value") or "").strip())
        if item.get("isLeaf") is True:
            if data.get("isEnable") is True and data.get("hide") is False and data.get("isOffLine") is False:
                yield "/".join(path), data.get("webParam3")
        elif item.get("children"):
            yield from _menus(item["children"], path)


def _block(body, spec, query):
    page = query["page"]
    if spec.kind == "scan":
        require(isinstance(body.get("vo"), dict) and body["vo"])
        return [body["vo"]], 1
    if spec.kind == "list":
        rows = body.get("voList")
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows))
        if not spec.unpaged:
            # Without a server total a full page may be truncated.
            require(page == 1 and len(rows) < PAGE_SIZE)
        return rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE], len(rows)
    require(spec.kind == "page" and isinstance(body.get("pageList"), dict))
    block = body["pageList"]
    count = block.get("count")
    require(type(count) is int and count >= 0)
    current = block.get("currentPage")
    size = block.get("pageSize")
    require(type(current) is int and type(size) is int)
    require((current, size) == (page, PAGE_SIZE) or
            (current == size == 0 and page == 1 and count <= PAGE_SIZE))
    rows = block.get("list", [] if not count else None)
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows))
    if rows and all(type(r.get("id")) is int and r["id"] > 0 for r in rows):
        require(len({r["id"] for r in rows}) == len(rows))
    return rows, count


class Reader:
    def __init__(self, broker, budget):
        self.broker, self.budget = broker, budget
        self.scope = self.identity()
        menu = self.request("GET", BEST_MENU_PATH, "/", best_payload)
        self.entries = tuple(_menus(menu["vo"]["menuTreeNode"]["children"]))
        require(self.entries, code="AUTH_REQUIRED")

    def request(self, method, route, page, consumer, **kwargs):
        remaining = self.budget.remaining()
        return self.broker.request_original_page(
            method, BEST_ORIGIN + route, allow_redirects=False, response_consumer=consumer,
            headers={"Origin": BEST_ORIGIN, "Referer": BEST_ORIGIN + page, "X-Requested-With": "XMLHttpRequest"},
            timeout=remaining, request_timeout=(min(5, remaining), remaining), deadline_monotonic=self.budget.deadline,
            **kwargs,
        )

    def identity(self):
        return self.request("GET", BEST_SITE_PATH, "/", lambda r: best_site_scope(r, require_company=True),
                            params={"jsonpCallback": BEST_SITE_CALLBACK})

    def notice_user(self):
        return self.request("GET", BEST_SITE_PATH, "/", lambda r: best_notice_user(r, self.scope),
                            params={"jsonpCallback": BEST_SITE_CALLBACK})

    def available(self):
        return [spec for spec in REPORTS if self.entries.count((spec.menu, spec.path)) == 1]

    def read(self, spec, query):
        require(spec in self.available(), code="REPORT_NOT_ALLOWED")
        if isinstance(spec, best_site_views.SiteView):
            return best_site_views.read(self, spec, query)
        if spec == tracking.BEST:
            result = tracking.best(self, query)
            require(self.identity() == self.scope, code="AUTH_REQUIRED")
            return result
        if isinstance(spec, Board):
            return read_board(self, spec, query)
        require(spec.method in {"GET", "POST"}
                and re.fullmatch(r"/ltlv5-war/(?:web|web-rate|ecosphere)/[A-Za-z0-9_/]+", spec.route)
                and re.fullmatch(r"/[A-Za-z0-9_/-]+", spec.path) and "//" not in spec.path + spec.route,
                code="PLATFORM_PAGE_CHANGED")
        args = spec.payload(query, self.scope)
        if spec.route == "/ltlv5-war/web/notice/searchNotice":
            args["specityPersonId"] = self.notice_user()
        key = "params" if spec.method == "GET" else "json"
        body = self.request(spec.method, spec.route, spec.path, _json, **{key: args})
        require(self.identity() == self.scope, code="AUTH_REQUIRED")
        if "specityPersonId" in args:
            require(self.notice_user() == args["specityPersonId"], code="AUTH_REQUIRED")
        rows, count = _block(body, spec, query)
        if "specityPersonId" in args:
            require(all(r.get("readed") is False and ("specityPersonId" not in r or
                        r["specityPersonId"] == args["specityPersonId"]) for r in rows))
        if spec.route == "/ltlv5-war/web/scan/searchArrScanForecast":
            require(args["forecastSiteIds"] == [self.scope[0]] and args["companyId"] == self.scope[1])
            require(all(str(row.get("forecastSiteId", row.get("siteId"))) == self.scope[0]
                        and isinstance(row.get("scanDate"), str)
                        and args["scanDateStart"] <= row["scanDate"] <= args["scanDateEnd"] for row in rows))
        if spec.check_site:
            require(str(args.get(spec.check_site)) == self.scope[0])
            require(all(str(r[spec.check_site]) == self.scope[0] for r in rows if spec.check_site in r))
        return table(query, spec.columns, rows, count)


@contextmanager
def open_reports(profile, budget):
    yield Reader(get_session_broker(profile), budget)
