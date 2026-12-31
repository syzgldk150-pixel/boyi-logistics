"""Ronghui MiniUI. Only reviewed list calls from the selected account's current menu."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
import hashlib
from html.parser import HTMLParser
import json
import re
from time import sleep

from agent.tms_runtime.platform_prepay_bills import PlatformBillError, _ronghui_rows, ronghui_columns, ronghui_widget
from agent.tms_runtime.platform_waybill_print import RONGHUI_MENU_URL, _read_user_info, _walk_menu
from agent.tms_runtime import tracking_reports as tracking
from agent.tms_runtime.report_table import Report, SNAPSHOT_SIZE, require, snapshot_table, table, unique
from agent.tms_runtime.ronghui_report_catalog import FORMS
from agent.tms_runtime.scripts.fetch_dispatch import resolve_login_site_code
from agent.tms_runtime.session_broker import get_session_broker
from shared.customer_problem_policy import ronghui_problem_role_matches
from shared.platform_reports import PAGE_SIZE, problem_day


@dataclass(frozen=True, kw_only=True)
class Form(Report):
    call: str
    grid: str = "datagrid"
    columns: str
    constants: tuple = ()
    bind: tuple = ()
    span: tuple = ()
    dates: tuple = ()
    blank: str = ""
    by_number: str = ""
    number_field: str = "BILL_CODE"
    local_number: bool = False
    size: int = PAGE_SIZE

    def payload(self, query, info):
        form = dict.fromkeys(self.blank.split(), "")
        form.update(self.constants)
        for key, source in self.bind:
            value = info.get(source)
            require(isinstance(value, (int, str)) and str(value).strip(), code="AUTH_REQUIRED")
            form[key] = str(value)
        if self.span or self.dates:
            first, last = (query[k].replace("-", "/") for k in ("date_from", "date_to"))
            span = json.dumps({"start": first + " 00:00:00", "end": last + " 23:59:59"}, separators=(",", ":"))
            form.update(dict.fromkeys(self.span, span))
            form.update(dict.fromkeys(self.dates, json.dumps({"start": first, "end": last}, separators=(",", ":"))))
        if "waybill_no" in query:
            require(self.by_number, code="REPORT_NOT_ALLOWED")
            if not self.local_number:
                form[self.by_number] = query["waybill_no"]
        form.update(pageIndex=query["page"] - 1, pageSize=self.size, sortField="", sortOrder="", totalColumns="[]")
        return form


_FORMS = tuple(Form(**item) for item in FORMS)
# 原站“有发未到”的两个网点字段和返回列交叉对应。两种方向均按当前登录网点核对。
_SENT = unique(item for item in _FORMS if item.call == "FIND_SCAN_SEND_NO_COME_LOGIN")
_INCOMING = replace(_SENT, name="有发未到查询（下一站为本站）", basis="扫描日期（下一站为本站，汽运）",
                    bind=(("SCAN_SITE_CODE", "loginSiteCode"),),
                    blank=_SENT.blank.replace("SCAN_SITE_CODE", "PRE_OR_NEXT_STATION_CODE"))
_SCAN = unique(item for item in _FORMS if item.call == "FIND_COME_SCAN_RECORD")


def _scan(label, call, value):
    return replace(_SCAN, name=f"扫描记录查询（{label}）", call=call,
                   constants=tuple((k, value if k == "SCAN_TYPE" else v) for k, v in _SCAN.constants))


_SCANS = (_SCAN, _scan("收件", "FIND_REC_SCAN_RECORD", "收件"), _scan("发件", "FIND_SEND_SCAN_RECORD", "发件"),
          _scan("派件", "FIND_DISP_SCAN_RECORD", "派件"), _scan("留仓件", "FIND_OTHER_SCAN_RECORD", "留仓"),
          _scan("自提件", "FIND_OTHER_SCAN_RECORD", "自提"), _scan("装车", "FIND_SEND_SCAN_RECORD", "装车"),
          _scan("卸车", "FIND_COME_SCAN_RECORD", "卸车"))
_VOLUME = unique(item for item in _FORMS if item.call == "FIND_CENTER_CARGO_VOLUME_SUM2")
_VOLUME_WINDOWS = replace(_VOLUME, name="分拨货量统计（分时）", basis="扫描日期（六个时段，空时段不列出，不合计）")
REPORTS = (*_FORMS, _INCOMING, *_SCANS[1:], _VOLUME_WINDOWS, *tracking.RONGHUI)


class _SettlementFilters(HTMLParser):
    """The two fee groups are the original page's visible, fully selected options."""

    def __init__(self):
        super().__init__()
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        key = values.get("id")
        if key not in ("TEMP3", "TEMP5"):
            return
        require(tag == "div" and key not in self.fields and values.get("name") == key
                and values.get("valuefield", "").upper() == "ID", code="PLATFORM_PAGE_CHANGED")
        options = json.loads(values["data"])
        chosen = values.get("value", "")
        require(isinstance(options, list) and 1 <= len(options) <= 100
                and all(isinstance(item, dict) for item in options)
                and re.fullmatch(r"[一-鿿A-Za-z0-9_.]{1,48}(?:,[一-鿿A-Za-z0-9_.]{1,48})*", chosen)
                and [str(item["ID"]) for item in options] == chosen.split(",")
                and len(set(chosen.split(","))) == len(options), code="PLATFORM_PAGE_CHANGED")
        self.fields[key] = chosen

    def read(self, html):
        self.feed(html)
        self.close()
        require(self.fields.keys() == {"TEMP3", "TEMP5"}, code="PLATFORM_PAGE_CHANGED")
        return self.fields


def _filtered_pages(reader, spec, query, page, arguments, include):
    """Read the complete site/date scope before slicing the requested page."""
    from agent.tms_runtime.scripts.get_scan import DEFAULT_PAGE_SIZE

    size = DEFAULT_PAGE_SIZE
    start = (query["page"] - 1) * PAGE_SIZE
    pages, result = set(), []
    matched = scanned = 0
    count = None
    while count is None or scanned < count:
        if scanned:
            require(reader.budget.remaining() > 1, code="REPORT_TIMEOUT")
            sleep(1)
        args = arguments(len(pages), size)
        block = _ronghui_rows(reader.session, page, spec.call, args, reader.budget.remaining())
        rows = block["rows"]
        if count is None:
            count = block["total"]
        require(type(count) is int and count >= 0 and count == block["total"]
                and isinstance(rows, list) and len(rows) == min(size, count - scanned))
        digest = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).digest()
        require(digest not in pages)
        pages.add(digest)
        for row in rows:
            require(isinstance(row, dict) and row.get("SCAN_SITE") == reader.info["loginSiteName"]
                    and query["date_from"] <= str(row.get("SCAN_DATE", ""))[:10].replace("/", "-") <= query["date_to"])
            if include(row):
                if "waybill_no" in query:
                    require(row.get("BILL_CODE"))
                    if str(row["BILL_CODE"]) != query["waybill_no"]:
                        continue
                if start <= matched < start + PAGE_SIZE:
                    result.append(row)
                matched += 1
        scanned += len(rows)
    return {"rows": result, "total": matched}


def _scan_rows(reader, spec, query, page, form):
    """The arrival and dispatch grids include unloading and loading. Filter only after a full count."""
    from agent.tms_runtime.scripts.get_scan import build_payload

    wanted = form["SCAN_TYPE"]
    source, kinds = {
        "FIND_COME_SCAN_RECORD": ("到件", {"到件", "卸车"}),
        "FIND_SEND_SCAN_RECORD": ("发件", {"发件", "装车"}),
    }[spec.call]

    seen = set()

    def include(row):
        # Check every source row before filtering. Two pages can overlap without being identical.
        record = row.get("ROW_ID")
        require(type(record) in (int, str) and str(record).strip() and str(record) not in seen)
        seen.add(str(record))
        require(row.get("SCAN_TYPE") in kinds and str(row.get("SCAN_SITE_CODE")) == reader.site)
        return row["SCAN_TYPE"] == wanted

    def arguments(index, size):
        return {**form, **build_payload(form["SCAN_DATE"], reader.site, source, index, size)}

    return _filtered_pages(reader, spec, query, page, arguments, include)


def _site_waybill_rows(reader, spec, query, page, form):
    # 单号模式会丢掉原页的网点和日期筛选。保持本站日期表单，在服务端逐行核对后取交集。
    require(form.get("SCAN_SITE_CODE") == reader.site and "BILL_CODE" not in form)

    def arguments(index, size):
        return {**form, "pageIndex": index, "pageSize": size}

    def include(row):
        if "SCAN_SITE_CODE" in row:
            require(str(row["SCAN_SITE_CODE"]) == reader.site)
        if spec in _SCANS:
            kind = form["SCAN_TYPE"]
            require(row.get("SCAN_TYPE") in ({kind, kind + "件"} if kind in ("留仓", "自提") else {kind}))
        return True

    return _filtered_pages(reader, spec, query, page, arguments, include)


class Reader:
    def __init__(self, session, budget):
        self.session, self.budget = session, budget
        self.site = resolve_login_site_code(session)
        self.info = _read_user_info(session)
        require(str(self.info.get("loginSiteCode") or "") == self.site, code="AUTH_REQUIRED")
        result = session.get(RONGHUI_MENU_URL, headers={"X-Requested-With": "XMLHttpRequest"},
                             timeout=budget.remaining(), allow_redirects=False)
        require(result.status_code == 200, code="AUTH_REQUIRED")
        body = result.json()
        nodes = body.get("result", {}).get("data")
        require(isinstance(nodes, list) and nodes, code="AUTH_REQUIRED")
        self.pages = {}
        for node, path in _walk_menu(nodes):
            page = ronghui_widget(node)
            if page:
                self.pages.setdefault("/".join(path), []).append(page)

    def available(self):
        return [form for form in REPORTS if len(self.pages.get(form.menu, ())) == 1]

    def read(self, spec, query):
        page = unique(self.pages.get(spec.menu, ()))
        response = self.session.get(page["url"], timeout=self.budget.remaining(), allow_redirects=False)
        require(response.status_code == 200, code="AUTH_REQUIRED")
        html = response.text
        if spec in tracking.RONGHUI:
            result = tracking.ronghui(self, page, html, query)
            resolve_login_site_code(self.session, explicit_site_code=self.site)
            return result
        require(re.search(r"(?<![A-Z0-9_])" + re.escape(spec.call) + r"(?![A-Z0-9_])", html),
                code="PLATFORM_PAGE_CHANGED")
        visible = ronghui_columns(html, spec.grid)
        expected = set(spec.columns.split())
        cols = [(c["field"], c["title"]) for c in visible if c["field"] in expected]
        require(cols, code="PLATFORM_PAGE_CHANGED")
        form = spec.payload(query, self.info)
        # The received-problem grid can repeat only part of page one on its last page.
        # Validate all original record IDs together before exposing any page.
        if spec.call == "FIND_SCAN_DISP_LIST" or spec.call in _PROBLEM_SITE:
            form.update(pageIndex=0, pageSize=SNAPSHOT_SIZE)
        if spec.call == "FIND_BILL_DISP_NEW":
            require("/billstock/findBillDispPage" in html, code="PLATFORM_PAGE_CHANGED")
        if spec.call == "FIND_TAB_ACCOUNT_LIST_SITE_SEND":
            form.update(_SettlementFilters().read(html))
        # A seven-day modification log can exceed 20 s. Share the same overall request budget, never replay it.
        slow = spec.call in ("FIND_CENTER_CARGO_VOLUME_SUM2", "FIND_SITE_COME_DATA", "FIND_TAB_MODIFY_BILL")
        try:
            if spec.call in ("FIND_TAB_RETURNBILL", "FIND_TAB_PRINT_COUNT"):
                return _site_documents(self, spec, query, page, form, cols)
            if spec.call == "FIND_CENTER_CARGO_VOLUME_SUM2":
                form["SITE_FB_CODE"] = _current_center(self, page, html)
                if spec == _VOLUME_WINDOWS:
                    return _volume_windows(self, page, html, form, query, cols)
            if spec in _SCANS and spec.call in ("FIND_COME_SCAN_RECORD", "FIND_SEND_SCAN_RECORD"):
                result = _scan_rows(self, spec, query, page, form)
            elif spec.local_number and "waybill_no" in query:
                result = _site_waybill_rows(self, spec, query, page, form)
            else:
                timeout = self.budget.remaining(ceiling=48 if slow else 20)
                result = _ronghui_rows(self.session, page, spec.call, form, timeout)
        except PlatformBillError as exc:
            require(False, code="AUTH_REQUIRED" if exc.code == "AUTH_REQUIRED" else "PLATFORM_REJECTED")
        resolve_login_site_code(self.session, explicit_site_code=self.site)
        rows = result["rows"]
        require(all(isinstance(row, dict) for row in rows))
        if spec.call in _PROBLEM_SITE:
            _problem_rows(self, spec, query, rows)
        if spec.call == "FIND_AREA_SITE_DATA":
            rows = [_area_row(row) for row in rows]
        if spec.call in ("FIND_ALL_TAB_SITE_PAGE", "FIND_BILL_DISP_NEW"):
            field = "DISPATCH_SITE_CODE" if spec.call == "FIND_BILL_DISP_NEW" else "SITE_CODE"
            require(all(str(row.get(field)) == self.site for row in rows), code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.call == "FIND_CENTER_CARGO_VOLUME_SUM2":
            _check_center(self, rows)
        if spec.call == "FIND_SCAN_COME_NO_SEND":
            require(all(row.get("SCAN_SITE") == self.info["loginSiteName"] for row in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.call == "FIND_SCAN_OTHER_LIST_EXCEL":
            require(form.get("SCAN_SITE_CODE") == self.site and all(
                row.get("SCAN_SITE") in (self.site, self.info["loginSiteName"])
                and ("SCAN_SITE_CODE" not in row or str(row["SCAN_SITE_CODE"]) == self.site)
                for row in rows), code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.call == "FIND_SITE_COME_DATA":
            require(all(row.get("PRE_OR_NEXT_STATION") in (self.site, self.info["loginSiteName"]) for row in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.call == "FIND_TAB_SITE_RECORD_PAGE":
            _check_record_station(self, rows)
        if spec.call == "FIND_CUSTOMER_DISP_LIST":
            require(all(str(row.get("OWNER_SITE_CODE")) == self.site
                        and row.get("OWNER_SITE") == self.info["loginSiteName"] for row in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.call == "FIND_TAB_SERVICE_LOG_PAGE":
            require(all(str(row.get("REGISTER_SITE_CODE")) == self.site or
                        row.get("REGISTER_SITE") == self.info["loginSiteName"] for row in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        if spec in _SCANS:
            kind = form["SCAN_TYPE"]
            allowed = {kind, kind + "件"} if kind in ("留仓", "自提") else {kind}
            require(all(row.get("SCAN_TYPE") in allowed and
                        row.get("SCAN_SITE") == self.info["loginSiteName"] for row in rows))
        if spec.call == _SENT.call:
            name = self.info.get("loginSiteName")
            key = "PRE_OR_NEXT_STATION" if spec == _INCOMING else "SCAN_SITE"
            require(name and all(row.get(key) == name for row in rows))
        if "waybill_no" in query:
            require(all(str(r.get(spec.number_field) or "") == query["waybill_no"] for r in rows))
        # 交接日期是班次的业务日，次日到港的任务仍属于所选交接日。
        for key in (*spec.span, *spec.dates):
            if key.startswith("SEARCH_DATE_RANGE") or key in {"DATE", "PLAN_ARRIVAL_TIME"}:
                continue
            if any(key in row for row in rows):
                require(all(query["date_from"] <= str(row.get(key) or "")[:10].replace("/", "-")
                            <= query["date_to"] for row in rows))
        if spec.call == "FIND_SCAN_DISP_LIST":
            return _dispatch_list(self, query, cols, rows, result["total"])
        if spec.call in _PROBLEM_SITE:
            return snapshot_table(query, cols, rows, result["total"])
        return table(query, cols, rows, result["total"], size=spec.size)


_PROBLEM_SITE = {"FIND_PROBLEM_REGISTER_LIST": "REGISTER_SITE", "FIND_PROBLEM_REC_LIST": "SEND_SITE"}


def _problem_rows(reader, spec, query, rows):
    """The login alone can include subordinate sites. Check the role on every source row."""
    field = _PROBLEM_SITE[spec.call]
    seen = set()
    for row in rows:
        require(ronghui_problem_role_matches(row, field, site=reader.info["loginSiteName"], code=reader.site),
                code="ACCOUNT_PLATFORM_MISMATCH")
        key, number, stamp = row.get("GUID"), row.get("BILL_CODE"), row.get("REGISTER_DATE")
        require(isinstance(key, str) and key.strip() and key not in seen
                and isinstance(number, str) and re.fullmatch(r"[a-zA-Z0-9]{6,36}", number))
        seen.add(key)
        require(query["date_from"] <= problem_day(stamp) <= query["date_to"])


def _area_row(row):
    # The area grid sometimes puts a line break next to the displayed signature time.
    # Leave embedded separators, links and markup to the standard cell checks.
    field = "TIME_LIMIT_FOR_SIGNING"
    raw = row.get(field)
    if not isinstance(raw, str) or not raw or raw == raw.strip("\r\n"):
        return row
    text = raw.strip("\r\n")
    require(len(raw) <= 256 and text.strip() and text.isprintable())
    return {**row, field: text}


def _check_record_station(reader, rows):
    name = reader.info.get("loginSiteName")
    require(name and all(str(row.get("SITE_CODE")) == reader.site and row.get("SITE_NAME") == name
                         for row in rows), code="ACCOUNT_PLATFORM_MISMATCH")


def _site_documents(reader, spec, query, page, form, cols):
    """Login alone does not filter these two MiniUI lists. Read the station fields explicitly."""
    print_log = spec.call == "FIND_TAB_PRINT_COUNT"
    sides = ("CREATE_SITE",) if print_log else ("SEND_SITE", "DISPATCH_SITE")
    day_key = "CREATE_DATE" if print_log else "REGISTER_DATE"
    merged = {}
    for index, side in enumerate(sides):
        if index:
            require(reader.budget.remaining() > 1, code="REPORT_TIMEOUT")
            sleep(1)
        params = {**form, side + "_CODE": reader.site, "pageIndex": 0, "pageSize": SNAPSHOT_SIZE}
        block = _ronghui_rows(reader.session, page, spec.call, params, reader.budget.remaining())
        rows, total = block["rows"], block["total"]
        require(type(total) is int and 0 <= total)
        require(total <= SNAPSHOT_SIZE, code="REPORT_SNAPSHOT_LIMIT")
        require(isinstance(rows, list) and len(rows) == total)
        seen = set()
        for row in rows:
            require(isinstance(row, dict) and reader.site and str(row.get(side + "_CODE")) == reader.site
                    and reader.info.get("loginSiteName") and row.get(side) == reader.info["loginSiteName"],
                    code="ACCOUNT_PLATFORM_MISMATCH")
            require(query["date_from"] <= str(row.get(day_key) or "")[:10].replace("/", "-") <= query["date_to"])
            if "waybill_no" in query:
                require(str(row.get(spec.number_field) or "") == query["waybill_no"])
            rid = row.get("ROW_ID")
            require(type(rid) in (str, int) and str(rid).strip() and str(rid) not in seen)
            key = str(rid)
            seen.add(key)
            if key in merged:
                # A local delivery may match both filters. Require the same station pair and visible record.
                old = merged[key]
                require(not print_log and all(old.get(k) == row.get(k) for k in (
                    "SEND_SITE_CODE", "DISPATCH_SITE_CODE", day_key, *(name for name, _ in cols))))
            else:
                merged[key] = row
    resolve_login_site_code(reader.session, explicit_site_code=reader.site)
    return snapshot_table(query, cols, list(merged.values()), len(merged))


def _check_center(reader, rows):
    require(all(isinstance(row, dict) and row.get("SITE_NAME") == reader.info["loginSiteName"] and
                ("SITE_CODE" not in row or str(row["SITE_CODE"]) == reader.site) for row in rows),
            code="ACCOUNT_PLATFORM_MISMATCH")


def _volume_windows(reader, page, html, form, query, cols):
    """Six explicit source ranges. Never retry a failed daily query or manufacture a daily sum."""
    require(query["page"] == 1, code="PAGE_OUT_OF_BOUNDS")
    require(query["date_from"] == query["date_to"] and form["LOGIN_SITE_CODE"] == reader.site
            and form["SITE_FB_CODE"] == reader.site, code="REPORT_NOT_ALLOWED")
    require(re.search(r'\bshowtime\s*=\s*["\']true["\']', html, re.I)
            and {"SITE_NAME", "TRANSFER__WEIGHT", "SEND_SETTLEMENT_WEIGHT", "DISP_SETTLEMENT_WEIGHT"}
            <= {field for field, _ in cols}, code="PLATFORM_PAGE_CHANGED")
    day = query["date_from"].replace("-", "/")
    result = []
    for start, stop in ((0, 6), (6, 12), (12, 14), (14, 16), (16, 18), (18, 24)):
        if start:
            sleep(0.35)
        first, last = f"{start:02}:00:00", f"{stop-1:02}:59:59"
        window = json.dumps({"start": f"{day} {first}", "end": f"{day} {last}"}, separators=(",", ":"))
        request = {**form, **dict.fromkeys(_VOLUME.span, window)}
        detail = _ronghui_rows(reader.session, page, _VOLUME.call, request, reader.budget.remaining())
        rows = detail["rows"]
        require(isinstance(rows, list) and type(detail["total"]) is int and len(rows) == detail["total"] <= 1)
        _check_center(reader, rows)
        for row in rows:
            require(any(row.get(key) not in (None, "") for key in
                        ("TRANSFER__WEIGHT", "SEND_SETTLEMENT_WEIGHT", "DISP_SETTLEMENT_WEIGHT")))
            result.append({**row, "range_start": first, "range_end": last})
    resolve_login_site_code(reader.session, explicit_site_code=reader.site)
    return table(query, [("range_start", "时段开始（北京）"), ("range_end", "时段结束（北京）"), *cols],
                 result, len(result))


def _current_center(reader, page, html):
    """Select only the signed-in centre, using the original filter's exact lookup."""
    require("SITE_FB_CODE" in html and "/dataQuery/findPageByCallId?id=FIND_SITE_CENTER_COMBOBOX" in html,
            code="PLATFORM_PAGE_CHANGED")
    candidates = _ronghui_rows(
        reader.session, page, "FIND_SITE_CENTER_COMBOBOX",
        {"key": reader.site, "pageIndex": 0, "pageSize": 50, "sortOrder": "", "sortField": ""},
        reader.budget.remaining(ceiling=10),
    )
    rows = candidates["rows"]
    require(candidates["total"] == len(rows) <= 50, code="REPORT_NOT_ALLOWED")
    matches = [r for r in rows if str(r.get("SITE_CODE")) == reader.site
               and r.get("SITE_NAME") == reader.info["loginSiteName"]]
    require(len(matches) == 1, code="REPORT_NOT_ALLOWED")
    return reader.site


def _dispatch_list(reader, query, cols, rows, total):
    # 同一主单可能对应数十条可见列完全相同的原站记录。只在一次完整响应内校验
    # 记录唯一性，不把内部 ROW_ID 带出站点，也不能按主单去重或重复累加票级金额。
    require(all(type(r.get("ROW_ID")) in (str, int) and str(r["ROW_ID"]).strip()
                and str(r.get("SCAN_SITE_CODE")) == reader.site
                and r.get("SCAN_SITE") == reader.info["loginSiteName"]
                and query["date_from"] <= str(r.get("SCAN_DATE") or "")[:10].replace("/", "-")
                <= query["date_to"] for r in rows))
    require(len({str(r["ROW_ID"]) for r in rows}) == len(rows))
    data = snapshot_table(query, cols, rows, total)
    data["columns"].insert(0, {"field": "result_row", "title": "本次结果行号"})
    start = (query["page"] - 1) * data["page_size"]
    for number, row in enumerate(data["rows"], start=start + 1):
        row["result_row"] = number
    return data


@contextmanager
def open_reports(profile, budget):
    with closing(get_session_broker(profile).open_capability_session("ronghui_home", validate=False)) as session:
        yield Reader(session, budget)
