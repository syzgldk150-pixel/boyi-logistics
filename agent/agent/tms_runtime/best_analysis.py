"""百世质量控制台，经原页面确认的明细、分组与交叉表。"""

from __future__ import annotations

from datetime import datetime
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from agent.tms_runtime.report_table import require, snapshot_table
from shared.platform_reports import ZONE, board_period

TEMPLATES = (
    dict(
        name="签收订单分析", menu="考核与异常/质量控制台/签收订单分析",
        path="/examineAndException/qualityBoard/signedOrderAnalysisNew", layout="DETAIL",
        titles=(
            "日期",
            "网点名称",
            "门店名称",
            "当月累计超3日及以上签收量",
            "累计应签量",
            "累计当月超3日及以上占比",
            "30天超期未签总量",
            "30天超1日未签量",
            "30天超2日未签量",
            "30天内超3日及以上未签量",
        ),
    ),
    dict(
        name="即派即签分析报表", menu="考核与异常/质量控制台/即派即签分析报表",
        path="/examineAndException/qualityBoard/bfrRecordSignAnalysisNew", layout="BIGROUP",
        titles=("统计日期", "签收网点", "签收门店", "签收总数", "即派即签数", "即派即签率"), dimensions=3,
    ),
    dict(
        name="网点交件及时率(新)", menu="考核与异常/质量控制台/网点交件及时率(新)",
        path="/examineAndException/qualityBoard/bfrDeliveryPromptnessNew", layout="BIGROUP",
        titles=(
            "录单日期",
            "寄件网点名称",
            "录单网点名称",
            "计划始发分拨分公司",
            "计划始发分拨",
            "交件及时率",
            "交件及时运单数",
            "交件及时但未关联班车运单数",
            "运单数",
            "班车延误运单数",
            "当日录单未发运单数",
            "超2日录单未发运单数",
            "超3日及以上录单未发运单数",
            "乱走货运单数",
            "未到规划时间运单数",
            "未维护班次运单数",
        ),
        dimensions=5,
    ),
    dict(
        name="扫描率看板(新)（汇总）", menu="考核与异常/质量控制台/扫描率看板(新)",
        path="/examineAndException/qualityBoard/bfrScanRateBoardNew", layout="BICROSS",
        titles=(
            "统计日期",
            "一二级网点",
            "派件-派件应扫票数",
            "派件-派件扫描量",
            "派件-派件扫描率",
            "到件-分拨发件子单数",
            "到件-网点到件量",
            "到件-到件扫描率",
            "发件-录单应发件数",
            "发件-实际扫描件数",
            "发件-网点发件扫描率",
            "发件差异-网点发件扫描件数",
            "发件差异-分拨到件扫描件数",
            "发件差异-有发有到件量",
            "发件准确件数",
            "发件差异-发件扫描准确率",
            "发件差异-无发有到件量",
            "发件差异-有发无到件量",
            "发件差异-车货关联一致量",
            "发件差异-无发无到件量",
        ),
        dimensions=2,
    ),
    dict(
        name="扫描率看板(新)（明细）", menu="考核与异常/质量控制台/扫描率看板(新)",
        path="/examineAndException/qualityBoard/bfrScanRateBoardNew", layout="DETAIL",
        titles=(
            "录单时间",
            "发件扫描时间",
            "一二级网点",
            "扫描站点",
            "录单站点",
            "经营类型",
            "主单号",
            "子单号",
            "发件扫描时间",
            "有效发件扫描",
            "留仓扫描时间",
            "发件关联任务单",
            "班车实际出发时间",
            "班车计划到港时间",
            "班车实际到港时间",
            "运行时长（无发车取发件-到港）",
            "是否到港延误",
            "运行时长（无发车取发件-到港）",
            "实际下一站到件时间",
            "交件分拨",
            "到件关联任务单",
            "是否同任务单",
            "干线最晚离港时间",
            "是否赶上干线班车",
            "是否准确扫描",
            "扫描判断",
        ),
    ),
    dict(
        name="破损看板(新)", menu="考核与异常/质量控制台/破损看板(新)", path="/examineAndException/qualityBoard/bfrDamagedBoardNew",
        layout="DETAIL",
        titles=(
            "运单号",
            "定责时间",
            "关单时间",
            "寄件门店",
            "寄件网点",
            "寄件分公司",
            "派件网点",
            "派件分公司",
            "最终罚款类型",
            "最终责任方名称",
            "最终责任方所属分公司",
            "最终异常件数",
            "最终金额",
            "最终关单小结",
            "保价服务类型",
            "专网产品",
            "是否VIP",
            "实际线路",
        ),
    ),
    dict(
        name="签收质量看板(新)（汇总）", menu="考核与异常/质量控制台/签收质量看板(新)",
        path="/examineAndException/qualityBoard/bfrQualityBoardNew", layout="BIGROUP",
        titles=(
            "日期",
            "网点",
            "门店",
            "签收及时率",
            "节点时效签收及时率",
            "应签票数",
            "及时签收票数",
            "节点时效及时签收票数",
            "应签未签票数",
            "超1日未签",
            "超2日未签",
            "超3日未签",
        ),
        dimensions=3,
    ),
    dict(
        name="签收质量看板(新)（明细）", menu="考核与异常/质量控制台/签收质量看板(新)",
        path="/examineAndException/qualityBoard/bfrQualityBoardNew", layout="DETAIL",
        titles=(
            "规定签收节点时间",
            "规定当日签收日期",
            "考核签收节点时间",
            "运单号",
            "责任网点",
            "责任门店",
            "签收类型",
            "规定签收节点是否及时",
            "考核签收节点是否及时",
            "服务方式",
            "四级派送方式",
            "有效节假日",
        ),
    ),
    dict(
        name="遗失看板(新)", menu="考核与异常/质量控制台/遗失看板(新)", path="/examineAndException/qualityBoard/bfrLostBoardNew",
        layout="DETAIL",
        titles=(
            "运单号",
            "定责时间",
            "关单时间",
            "寄件门店",
            "寄件网点",
            "寄件分公司",
            "派件网点",
            "派件分公司",
            "最终罚款类型",
            "最终责任方名称",
            "最终责任方所属分公司",
            "最终异常件数",
            "最终金额",
            "最终关单小结",
            "保价服务类型",
            "专网产品",
            "是否VIP",
            "实际线路",
        ),
    ),
    dict(
        name="网点到件扫描及时率(新)", menu="考核与异常/质量控制台/网点到件扫描及时率(新)",
        path="/examineAndException/qualityBoard/arrivalScanPromptnessNew", layout="BIGROUP",
        titles=("统计日期", "网点", "应到件量", "及时到件量", "超时到件量", "未到件量", "到件扫描及时率"), dimensions=2,
    ),
)


def _head(items):
    require(isinstance(items, list) and items and all(
        isinstance(x, dict) and isinstance(x.get("text"), str) for x in items), code="PLATFORM_PAGE_CHANGED")
    return tuple(x["text"] for x in items)


def _field(item):
    require(isinstance(item, dict))
    # Preserve the original rendered rate/amount, including zero, and never fill a missing fact.
    for key in ("formatText", "text", "value"):
        value = item.get(key)
        if value is not None and value != "":
            require(type(value) in (str, int, float))
            return value
    require(any(key in item for key in ("value", "text", "formatText")))
    return None


def _values(items, count, ids=None):
    require(isinstance(items, list) and len(items) == count and all(isinstance(v, dict) for v in items))
    if ids and any(item.get("dId") for item in items):
        require(tuple(v.get("dId") for v in items) == ids)
    return [_field(item) for item in items]


def _detail(body, spec):
    require(_head(body.get("header")) == spec.titles, code="PLATFORM_PAGE_CHANGED")
    require(body.get("hasNext") is False and body.get("hasPrevious") is False)
    items = body.get("items")
    require(isinstance(items, list) and type(body.get("row")) is int and body["row"] == len(items))
    keys = tuple(h.get("dId") for h in body["header"])
    require(all(keys) and len(keys) == len(set(keys)))
    result = []
    for item in items:
        require(isinstance(item, dict) and not item.get("children"))
        values = _values(item.get("values"), len(spec.titles), keys)
        require(any(v is not None for v in values))
        result.append(values)
    return result


def _groups(body, spec):
    count = len(spec.titles) - spec.dimensions
    if spec.layout == "BICROSS":
        require(all(body.get(key) is False for key in ("hasXNext", "hasXPrev", "hasYNext", "hasYPrev")))
        top, left = body.get("top"), body.get("left")
        require(isinstance(top, dict) and isinstance(left, dict) and _head(top.get("header")) == ("指标名称",))
        heads = top.get("items")
        require(isinstance(heads, list) and len(heads) == 1 and isinstance(heads[0], dict))
        require(_head(heads[0].get("children")) == spec.titles[spec.dimensions:]
                and _head(left.get("header")) == (*spec.titles[:spec.dimensions], *(["--"] * count)),
                code="PLATFORM_PAGE_CHANGED")
        body, ids = left, None
    else:
        require(_head(body.get("header")) == spec.titles, code="PLATFORM_PAGE_CHANGED")
        ids = tuple(h.get("dId") for h in body["header"][spec.dimensions:])
        require(all(ids) and len(ids) == len(set(ids)))
    require(body.get("hasNext") is False and body.get("hasPrev") is False)
    roots = body.get("items")
    require(isinstance(roots, list) and len(roots) == 1 and isinstance(roots[0], dict)
            and not roots[0].get("text") and not roots[0].get("dId"))
    rows = []

    def visit(node, path):
        require(isinstance(node, dict) and len(path) <= spec.dimensions)
        children = node.get("children")
        require(children is None or isinstance(children, list))
        if children:
            require(len(path) < spec.dimensions)
            for child in children:
                require(isinstance(child, dict) and isinstance(child.get("text"), str) and child["text"])
                visit(child, (*path, child["text"]))
            return
        vals = _values(node.get("values"), count, ids)
        # FineBI returns a null aggregate even on an empty result. This is not one transaction.
        if not path or all(v == "合计" for v in path):
            if all(v is None for v in vals):
                return
            require(not path or len(path) == spec.dimensions)
            path = path or ("合计",) * spec.dimensions
        require(len(path) == spec.dimensions)
        rows.append([*path, *vals])

    visit(roots[0], ())
    return rows


def render_board(spec, query, envelope, dates):
    require(isinstance(envelope, dict) and envelope.get("success") is True
            and str(envelope.get("code")) in ("0", "200") and not envelope.get("errorCode"),
            code="PLATFORM_REJECTED")
    body = envelope.get("data")
    require(isinstance(body, dict) and body.get("resultType") == spec.layout, code="PLATFORM_PAGE_CHANGED")
    period = board_period(spec.name, datetime.now(ZONE).date())
    require(dates == [period["start"], period["end"]], code="PLATFORM_PAGE_CHANGED")
    values = _detail(body, spec) if spec.layout == "DETAIL" else _groups(body, spec)
    cols = [(f"v{i}", title) for i, title in enumerate(spec.titles) if title != "最终关单小结"]
    rows = [{f"v{i}": cell for i, cell in enumerate(row)} for row in values]
    return {**snapshot_table(query, cols, rows, len(rows)), "period": period}


_ROOT = "/ltlv5-war/bi-proxy/"
_API = _ROOT + "webroot/decision/"
_EMBED = "/ltlv5-war/ecosphere/finebi/embed-url"
_HOST = "v5.800best.com"
_WIDGET = _API + "v5/design/widget/data"


class Analysis:
    """Accept only this menu's native report navigation, metadata and read-only widgets."""

    def __init__(self, spec):
        self.spec = spec
        self.report = None
        self.target_path = None
        self.metadata = False
        self.pending = []
        self.limit = sum(t["path"] == spec.path for t in TEMPLATES)
        require(1 <= self.limit <= 2, code="REPORT_NOT_ALLOWED")

    def allow(self, req, url, main):
        get, path = req.method == "GET", url.path
        if main:
            if get and path == _EMBED and req.resource_type == "xhr" and not self.report:
                params = parse_qs(url.query, keep_blank_values=True)
                ids = params.get("reportId")
                if (set(params) == {"reportId", "_"} and len(ids) == 1
                        and re.fullmatch("[A-Za-z0-9_-]{32}", ids[0])
                        and len(params["_"]) == 1 and re.fullmatch(r"[0-9]{10,15}", params["_"][0])):
                    self.report = ids[0]
                    return "embed"
            return ""
        if not self.report or ".." in path or not path.startswith(_ROOT):
            return ""
        if get and req.resource_type == "document":
            if (not self.target_path and re.fullmatch(_ROOT + r"e/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", path)
                    and 0 < len(url.query) <= 2048):
                return "open-view"
            if self.target_path and path == self.target_path and not url.query:
                return "document"
        if not self.target_path:
            return ""
        if get and (req.resource_type in ("stylesheet", "script") and path == _API + "file"
                    or req.resource_type == "font" and path == _API + "resources"):
            return "asset"
        if req.resource_type != "xhr":
            return ""
        if get and (path == _API + "v5/design/report/pool/custom"
                    or re.fullmatch(_API + r"v5/plugin/custom/[A-Za-z]+/list", path)):
            return "application"
        if req.method == "POST":
            if path == _API + "v5/design/report/" + self.report + "/widgets/detail" and not self.metadata:
                self.metadata = True
                return "layout"
            if path == _WIDGET and self.metadata:
                return "widget"
        return ""

    def redirect(self, request, response):
        require(response.status == 302 and self.target_path is None, code="PLATFORM_PAGE_CHANGED")
        location = response.headers.get("location", "")
        target = urlsplit(urljoin(request.url, location))
        require(target.scheme == "https" and target.netloc == _HOST and not target.query and not target.fragment
                and re.fullmatch(_ROOT + r"(?:[A-Za-z0-9_-]+/){3}view", target.path),
                code="PLATFORM_PAGE_CHANGED")
        self.target_path = target.path

    def accept(self, frame, body):
        require(len(self.pending) < self.limit and isinstance(body, dict) and body.get("success") is True
                and isinstance(body.get("data"), dict), code="PLATFORM_REJECTED")
        self.pending.append((frame, body))
        # Every expected widget must finish. Never treat one tab as the entire page.
        if len(self.pending) < self.limit:
            return None
        allowed = {t["layout"] for t in TEMPLATES if t["path"] == self.spec.path}
        require(all(f == frame for f, _ in self.pending)
                and {d["data"].get("resultType") for _, d in self.pending} == allowed,
                code="PLATFORM_PAGE_CHANGED")
        return next(pair for pair in self.pending if pair[1]["data"]["resultType"] == self.spec.layout)

    def render(self, frame, body, query):
        require(urlsplit(frame.url).path == self.target_path, code="PLATFORM_PAGE_CHANGED")
        dates = frame.evaluate(r"""() => Array.from(document.querySelectorAll('div,span'))
            .filter(e=>!e.childElementCount && e.offsetWidth && e.offsetHeight)
            .map(e=>e.innerText.trim()).filter(t=>/^20\d\d-\d\d-\d\d$/.test(t)).slice(0,3)""")
        return render_board(self.spec, query, body, dates)
