"""Exact, read-only BEST list views. Use public table cells, never private server DTOs."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from agent.tms_runtime.best_prepay_bills import _window
from agent.tms_runtime.report_browser import timeout_ms
from agent.tms_runtime.report_table import require, table
from agent.tms_runtime.session_best_adapter import (
    BEST_SITE_CALLBACK, BEST_SITE_PATH, _best_context, _site_scope,
)
from shared.platform_reports import ZONE


@dataclass(frozen=True)
class Listing:
    name: str
    menu: str
    path: str
    basis: str
    system: str
    route: str
    size: int
    width: int
    columns: tuple
    date_column: str
    key: str
    manual: bool = False


APPEAL = Listing(
    "问题件申诉", "考核与异常/质量稽查（网点）/问题件申诉", "/examineAndException/qualityInspect/errorAppeal",
    "问题件生成时间", "HONG-QIAO", "/hong-qiao/appeal/searchDutys", 30, 26,
    ((1, "bill", "运单号"), (2, "issue", "问题件编号"), (3, "source", "订单来源"),
     (4, "level1", "一级类目"), (5, "level2", "二级类目"), (7, "branch", "网点编码"),
     (9, "created", "问题件生成时间"), (12, "filed", "申诉提交时间"), (13, "stage", "申诉环节"),
     (14, "category", "申诉类型"), (16, "status", "审批状态"), (19, "data_source", "数据来源"),
     (23, "assessment_from", "考核起始日期"), (24, "assessment_to", "考核结束日期")),
    "created", "issue",
)
FEEDBACK = Listing(
    "网点异议反馈", "考核与异常/投诉(新)/网点异议反馈", "/examineAndException/complaints/crmFeedback",
    "考核日期", "CRM", "/api/v1/objectionFeedback/getPageList", 10, 15,
    ((1, "department", "考核部门"), (2, "kind", "工单类型"), (3, "issue", "问题编码"),
     (4, "bill", "运单号"), (6, "assessment", "考核日期"), (7, "item", "考核项"),
     (10, "created", "创建时间"), (11, "filed", "提交时间"), (12, "status", "状态")),
    "assessment", "issue",
)
# The fine-warning page's initial list and the explicit 查询 button post this same
# paginated, date-only filter. No per-issue /accept, handoff or status action is allowed.
FINE = Listing(
    "网点罚款预警", "考核与异常/投诉(新)/网点罚款预警", "/examineAndException/complaints/crmFineWarning",
    "考核日期", "CRM", "/api/v1/fine/acceptList", 10, 16,
    ((1, "department", "考核部门"), (2, "kind", "工单类型"), (3, "issue", "问题编码"),
     (4, "bill", "运单号"), (6, "category", "问题类型"), (7, "type", "运单类型"),
     (8, "assessment", "考核日期"), (9, "item", "考核项"), (10, "site", "处罚站点"),
     (11, "calls", "来电次数"), (12, "urge", "催单时间"), (13, "created", "创建时间"),
     (14, "fine", "罚款状态"), (15, "status", "状态")),
    "assessment", "issue",
)
DISPATCH = Listing(
    "网点派车", "日常工具/网点派车/网点派车", "/tools/siteDispatchCar/dispatchingManagement",
    "派车操作日", "V5", "/ltlv5-war/web/siteJobRequest/pageList", 30, 25,
    ((0, "job", "任务单号"), (2, "handover", "交接件网点"), (3, "parent", "上级站点"),
     (5, "day", "派车操作日"), (6, "frequency", "派件频次"), (7, "kind", "派车类型"),
     (8, "shift", "班次"), (9, "attribute", "任务属性"), (10, "status", "任务状态"),
     (11, "hub", "交接件分拨"), (12, "class_name", "车辆种类"), (14, "model", "车辆类型"),
     (17, "arrival", "要求到港时间"), (18, "departure", "要求离港时间"),
     (19, "arrived", "到港考勤状态"), (20, "departed", "离港考勤状态"),
     (22, "created", "创建时间"), (23, "created_type", "创建类型")),
    "day", "job",
)
REQUEST = Listing(
    "网点请车", "日常工具/网点派车/网点请车", "/tools/siteDispatchCar/siteUseCar",
    "派车操作日期", "V5", "/ltlv5-war/web/branchCarRequest/pageList", 20, 31,
    ((0, "job", "任务单号"), (1, "station", "网点名称"), (2, "hub", "分拨名称"),
     (3, "shift", "班次"), (4, "frequency", "频次"), (5, "kind", "任务单类型"),
     (6, "application", "申请状态"), (7, "applied", "申请日期"),
     (8, "start", "用车开始时间"), (9, "end", "用车结束时间"),
     (10, "planned_departure", "网点计划出发时间"), (11, "planned_arrival", "网点计划到达时间"),
     (12, "hub_departure", "分拨计划出发时间"), (13, "hub_arrival", "分拨计划到达时间"),
     (14, "requested_model", "申请车型"), (20, "reply_model", "反馈车型"),
     (24, "status", "任务状态"), (25, "deducted", "是否扣款"), (26, "deducted_at", "扣款时间"),
     (27, "created", "创建时间"), (28, "answered", "反馈时间"), (29, "confirmed", "确认时间")),
    "", "job",
)
DECLARE = Listing(
    "申报", "考核与异常/投诉(新)/申报", "/examineAndException/complaints/transOrder",
    "申报时间", "V5", "/ltlv5-war/web/complaints/pageList", 30, 13,
    ((2, "created", "申报时间"), (3, "bill", "申报运单"), (4, "kind", "申报类型"),
     (5, "origin", "申报网点"), (8, "target", "接收网点"), (11, "status", "申报状态")),
    "created", "bill", manual=True,
)
LISTINGS = {s.name: s for s in (APPEAL, FEEDBACK, FINE, DISPATCH, REQUEST, DECLARE)}


def site_context(reader):
    data = reader.request("GET", BEST_SITE_PATH, "/", _best_context, params={"jsonpCallback": BEST_SITE_CALLBACK})
    require(_site_scope(data, require_company=True) == reader.scope, code="AUTH_REQUIRED")
    site = data["siteVo"]
    require(isinstance(site.get("name"), str) and site["name"].strip(), code="AUTH_REQUIRED")
    parent = site.get("parentSiteId")
    require(parent is None or type(parent) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,19}", str(parent)),
            code="AUTH_REQUIRED")
    return int(reader.scope[0]), site["name"], str(parent) if parent else None


def _form(spec, site, start, end, page):
    first, last = start + " 00:00:00", end + " 23:59:59"
    paging = {"currentPage": page, "pageSize": spec.size}
    if spec == APPEAL:
        return dict(errorTypeId=1053, codeList=None, startTime=first, endTime=last, appealStage=None,
                    auditStatus=None, importParentCategory=None, importProblemCategory=None,
                    prcId=None, source=None, importBatchNo=None, originName=None, **paging)
    if spec in (FEEDBACK, FINE):
        begin = datetime.fromisoformat(start).replace(tzinfo=ZONE)
        finish = datetime.fromisoformat(end).replace(tzinfo=ZONE) + timedelta(days=1)
        if spec == FINE:
            return dict(expressCode="", tag="", issueCode="", pageType="ACCEPT",
                        assessmentDateStart=int(begin.timestamp()) * 1000, assessmentDateEnd=int(finish.timestamp()) * 1000 - 1,
                        createTimeStart=None, createTimeEnd=None, pageNumber=page, objectsPerPage=spec.size)
        return dict(expressCode="", tag="", issueCode="", reviewer="", pageType="FEEDBACK",
                    assessmentBeginDate=int(begin.timestamp()) * 1000, assessmentEndDate=int(finish.timestamp()) * 1000 - 1,
                    submitBeginTime=None, submitEndTime=None, pageNumber=page, objectsPerPage=spec.size)
    if spec == DISPATCH:
        return dict(code=None, siteId=site[0], siteName=site[1], dispatchingDateBegin=first, dispatchingDateEnd=last,
                    type=None, jobStatus=None, hubId=None, hubName=None, jobType=None, currentSiteType="site",
                    frequencyRateDispatchList=[], **paging)
    if spec == REQUEST:
        stamps = _window(start, end)
        return dict(siteId=site[0], dispatchingDateBegin=stamps["dateStart"], dispatchingDateEnd=stamps["dateEnd"],
                    **paging)
    require(spec == DECLARE, code="REPORT_NOT_ALLOWED")
    return dict(createTimeFrom=first, createTimeEnd=last, codeList=[], typeList=[], status=None, **paging)


def payload(spec, site, original, query):
    today = datetime.now(ZONE).date()
    start = today.replace(day=1) if spec == DECLARE else today - timedelta(days=6 if spec == APPEAL else 7)
    expected = _form(spec, site, start.isoformat(), today.isoformat(), 1)
    require(isinstance(original, dict) and original == expected
            and all(type(original[k]) is type(v) for k, v in expected.items()), code="PLATFORM_PAGE_CHANGED")
    return _form(spec, site, query["date_from"], query["date_to"], query["page"])


def _in_range(value, query):
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[01][0-9]-[0-3][0-9](?:[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?Z?)?", value):
        return False
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo:
            instant = instant.astimezone(ZONE)
    except ValueError:
        return False
    return query["date_from"] <= instant.date().isoformat() <= query["date_to"]


def _page(body, spec, query, site):
    require(isinstance(body, dict) and str(body.get("code")) == "200", code="PLATFORM_REJECTED")
    info = body.get("pageList")
    require(isinstance(info, dict))
    total, current, size, rows = (info.get(k) for k in ("count", "currentPage", "pageSize", "list"))
    page = query["page"]
    require(all(type(v) is int and v >= 0 for v in (total, current, size)))
    require((current, size) == (page, spec.size)
            or spec in (DISPATCH, REQUEST) and current == size == 0 and page == 1 and total <= spec.size)
    first = (page - 1) * spec.size
    require(not first or first < total, code="PAGE_OUT_OF_BOUNDS")
    require(isinstance(rows, list) and len(rows) == min(spec.size, total - first)
            and all(isinstance(r, dict) for r in rows))
    if spec in (DISPATCH, REQUEST):
        for row in rows:
            owner = str(row.get("siteId") or "")
            require(owner == str(site[0]) or spec == DISPATCH and site[2] is not None and owner == site[2]
                    and row.get("currentSite") is True, code="AUTH_REQUIRED")
            require(row.get("currentSite") is not False and _in_range(row.get("dispatchingDate"), query))
    return total, rows


def _visible(spec, query, total, count, view, original):
    headings, cells = view
    require(headings == [label for _, _, label in spec.columns]
            and isinstance(cells, list) and len(cells) == count, code="PLATFORM_PAGE_CHANGED")
    keys = [key for _, key, _ in spec.columns]
    rows = []
    for index, values in enumerate(cells):
        require(len(values) == len(keys) and all(isinstance(v, str) and len(v) <= 80 for v in values))
        row = dict(zip(keys, values))
        require(re.fullmatch(r"[a-zA-Z0-9_-]{3,50}", row[spec.key]))
        if "bill" in row:
            require(re.fullmatch(r"[a-zA-Z0-9_-]{0,40}", row["bill"]))
        if spec.date_column:
            require(_in_range(row[spec.date_column], query))
        if spec in (DISPATCH, REQUEST):
            require(row["job"] == original[index].get("code"))
        rows.append(row)
    if spec != DECLARE:
        require(len({row[spec.key] for row in rows}) == len(rows))
    return table(query, tuple((k, n) for _, k, n in spec.columns), rows, total, size=spec.size)


def render(frame, body, query, budget, spec, site, complaint_block):
    if spec in (FEEDBACK, FINE):
        total, count = complaint_block(body, query)
        original = None
    else:
        total, original = _page(body, spec, query, site)
        count = len(original)
    # Fixed columns, cloned headers and hidden placeholders are separate tables in V5.
    # Read only the visible data table and explicitly selected cells in the verified frame.
    args = {"width": spec.width, "count": count, "indices": [i for i, _, _ in spec.columns]}
    frame.wait_for_function("""({width, count}) => {
        const tables = Array.from(document.querySelectorAll('table'))
        const headers = tables.filter(t => t.tHead?.rows[0]?.cells.length === width && t.offsetHeight)
        const body = tables.filter(t => !t.tHead && t.offsetHeight && t.rows[0]?.cells.length === width)
        return headers.length === 1 && body.length === (count ? 1 : 0)
            && (!count || body[0].rows.length === count)
    }""", arg=args, timeout=timeout_ms(budget, 6))
    view = frame.evaluate("""({width, indices}) => {
        const tables = Array.from(document.querySelectorAll('table'))
        const headers = tables.filter(t => t.tHead?.rows[0]?.cells.length === width && t.offsetHeight)
        const bodies = tables.filter(t => !t.tHead && t.offsetHeight && t.rows[0]?.cells.length === width)
        if (headers.length !== 1 || bodies.length > 1) return [[],[]]
        const cells = row => indices.map(i => row.cells[i]?.innerText.trim())
        return [cells(headers[0].tHead.rows[0]), bodies.flatMap(t => Array.from(t.rows, cells))]
    }""", args)
    return _visible(spec, query, total, count, view, original)
