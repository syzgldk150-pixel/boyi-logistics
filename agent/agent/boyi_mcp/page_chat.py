"""Exact account and report selection in a private Console conversation."""
from __future__ import annotations

import re

from agent.agent_actions.spec import ActionSpec
from agent.boyi_mcp import ToolProblem, reports
from agent.boyi_mcp.report_filters import ACCOUNTS_BY_NAME, PLATFORMS_BY_NAME, period_args
from agent.harness.sidecar import SidecarResult
from shared.agent_action_audit import ActionDecision
from shared.identity_permissions import in_private_chat
from shared.platform_reports import ACCOUNTS, BEST_PROBLEM_RECEIVED, LABELS, checked

_READ = ActionSpec(action_id="logistics.original_reports", title="原站报表查询", effect="read", capability="business.query")
_START = re.compile(r"^(?:(?:请|帮我|麻烦|我想|给我))*(?:查一查|查询一下|查一下|查询|查看|查下|查|看看|列出)")
_HELP = "请指定一个平台、业务账号和报表名，例如“查昨天融辉大祥站的收到问题件”或“查询韵达原站报表清单”。"
_LIST = {"报表", "报表清单", "报表列表", "有哪些报表", "可查报表", "有哪些查询", "报表目录", "菜单"}
_RECEIVED = {"收到的问题件", "收到问题件", "接收的问题件", "我是接收方的问题件"}
_REPORTED = {"登记的问题件", "登记问题件", "发出的问题件", "发布的问题件", "我是登记方的问题件"}
_PROBLEM_LABELS = {
    platform: {received: _RECEIVED, reported: _REPORTED}
    for platform, (received, reported) in reports.PROBLEM_REPORTS.items()
}
_PROBLEM_LABELS["yunda"][reports.PROBLEM_REPORTS["yunda"][0]] = _RECEIVED | {"发布给我的问题件"}
_PROBLEM_LABELS["yunda"][reports.PROBLEM_REPORTS["yunda"][1]] = _REPORTED | {"我发布的问题件"}
_PROBLEM_LABELS["best"][BEST_PROBLEM_RECEIVED] = _RECEIVED | {"本公司问题件处理（接收方）"}
_ACCOUNT_NAMES = {**ACCOUNTS_BY_NAME, "操作场": "ronghui_default", "邵阳操作场": "ronghui_default",
                  "一级网点": "yunda_default", "网点": "best_default", "快运网点": "best_default"}


def _take(text, lookup):
    """Consume one explicitly named scope. Never choose the first of two mentions."""
    found = []
    for label in sorted(lookup, key=len, reverse=True):
        if label in text:
            text = text.replace(label, "", 1)
            found.append(lookup[label])
            if label in text:
                raise ToolProblem(_HELP)
    if len(found) > 1:
        raise ToolProblem(_HELP)
    return text, found[0] if found else None


def _suffix(text, platforms):
    """Match the longest menu label before interpreting words in its prefix as an account."""
    from agent.tms_runtime.platform_reports import _adapter

    matches = [(word, None, None) for word in _LIST if text.endswith(word)]
    for platform in platforms:
        for spec in _adapter(platform).REPORTS:
            short = re.sub(r"(?:管理|查询|列表)$", "", spec.name)
            names = {spec.name, short if len(short) >= 4 else spec.name}
            names.update(_PROBLEM_LABELS.get(platform, {}).get(spec.name, ()))
            for label in names:
                if text.endswith(label):
                    matches.append((label, platform, spec.name))
    if not matches:
        return None
    length = max(len(row[0]) for row in matches)
    return text[:-length], [(p, name) for label, p, name in matches if len(label) == length]


def page_args(message, today):
    text = re.sub(r"\s+", "", message).replace("大祥s", "大祥S").rstrip("！!?？。")
    explicit = "原站" in text or "报表" in text
    platforms = {p for label, p in PLATFORMS_BY_NAME.items() if label in text}
    if not _START.match(text) or not platforms:
        return None
    text = _START.sub("", text, count=1)
    page = re.search(r"第([1-9][0-9]{0,3})页$", text)
    if page:
        text = text[:page.start()].rstrip("的，,")
    bill = re.search(r"(?:运单号|单号)[：:]?([a-zA-Z0-9]{6,36})$", text)
    if bill:
        text = text[:bill.start()].rstrip("的，,")
    destination = None
    if "best" in platforms and "路由" in text:
        route = re.fullmatch(r"(.*?)(?:路由(?:查询)?[，,]?(?:目的地|到|至)[：:]?(.+)|(?:到|至)(.+?)的?路由(?:查询)?)", text)
        if not route and ("/" in text or "路由查询" in text and not text.endswith("路由查询")):
            raise ToolProblem("百世路由每次只查一个目的地，请提供省/市/区县全名。")
        if route:
            destination = route[2] or route[3]
            text = route[1].rstrip("，,") + "路由查询"
    matched = _suffix(text, platforms)
    if not matched:
        if len(platforms) == 1 and text.endswith("问题件"):
            raise ToolProblem("请说明查收到还是登记的问题件，例如“查融辉大祥站收到的问题件”或“查百世登记的问题件”。")
        if explicit:
            raise ToolProblem("没有找到唯一匹配的报表。请先查询该账号的原站报表清单。")
        return None
    prefix, choices = matched
    prefix, filters = period_args(prefix, today)
    prefix, platform = _take(prefix, PLATFORMS_BY_NAME)
    prefix, account_id = _take(prefix, _ACCOUNT_NAMES)
    prefix = prefix.replace("原站", "", 1).strip("的，,:：")
    if not platform or prefix:
        raise ToolProblem(_HELP)
    if page:
        filters["page"] = int(page[1])
    if bill:
        filters["waybill_no"] = bill[1]
    if destination:
        filters["destination"] = destination
    names = [label for p, label in choices if p == platform]
    if len(names) > 1:
        raise ToolProblem("请说明报表全名，可选“" + "”、“".join(names) + "”。")
    if names:
        action = "query"
        filters["report"], = names
    elif (None, None) in choices:
        if filters:
            raise ToolProblem("报表清单没有日期、页码和单号筛选。请先指定报表名称。")
        action = "list"
    else:
        raise ToolProblem(_HELP)
    accounts = dict(ACCOUNTS[platform])
    if not account_id and len(accounts) == 1:
        account_id, = accounts
    if account_id not in accounts:
        raise ToolProblem("请明确" + LABELS[platform] + "业务账号，可选" + "、".join(accounts.values()) + "。")
    try:
        return checked(dict(platform=platform, account_id=account_id, action=action, **filters), today=today)
    except ValueError as error:
        raise ToolProblem(str(error)) from None


def report_text(data):
    label = dict(ACCOUNTS[data["platform"]])[data["account_id"]]
    lines = [f"{LABELS[data['platform']]} · {label} · {data['fetched_at']}（北京时间）"]
    if data["action"] == "list":
        lines.append(f"当前可查 {data['total']} 张原站报表。")
        lines.extend(item["report"] + ("（需要单号）" if item["requires_waybill"] else "")
                     + ("（需要目的省/市/区县）" if item.get("requires_destination") else "")
                     + (" · " + item["scope_note"] if item.get("scope_note") else "") for item in data["reports"])
    else:
        lines.append(data["report"])
        if data.get("destination"):
            lines.append("目的地 " + data["destination"])
        if data.get("scope_note"):
            lines.append(data["scope_note"])
        if data.get("date_basis"):
            period = data.get("period") or {"start": data["date_from"], "end": data["date_to"]}
            lines.append(f"{data['date_basis']} {period['start']} 至 {period['end']}")
        if not data["rows"]:
            lines.append("无数据。")
        else:
            lines.append(f"原站共 {data['total']} 条，第 {data['page']} 页。以下摘录本页前 5 条的部分字段。")
            for i, row in enumerate(data["rows"][:5], 1):
                fields = [f"{col['title']} {row[col['field']]}" for col in data["columns"]
                          if row.get(col["field"]) not in (None, "")]
                lines.append(f"{i}. " + " · ".join(fields[:6])[:720])
            if data["has_more"]:
                lines.append(f"如需下一页，请在同一查询末尾加“第{data['page'] + 1}页”。")
            lines.append("可在助手的“原站报表”中查看明细和导出。")
    return "\n".join(lines)


def page_reply(actor, message, request_id, business_actions, handbook_provider, today):
    try:
        args = page_args(message, today)
    except ToolProblem as error:
        return SidecarResult(str(error), 0)
    if args is None:
        return None
    if not business_actions or not in_private_chat():
        return SidecarResult("请在本人的后台助手中查询原站报表。", 0, audit_error_code="PRIVATE_CHAT_ONLY")
    calls = 0

    def check():
        decision = business_actions.gateway.decide(
            _READ, actor=actor, arguments={}, message=message,
            handbook=handbook_provider() if handbook_provider else None,
        )
        if decision.decision != "EXECUTE" or not business_actions.can_read_platform_reports(actor):
            raise ToolProblem(decision.reason or "当前身份不能查询原站报表。")

    try:
        check()
        calls += 1
        envelope = business_actions.turn(actor, request_id).read_platform_report(args)
        check()
        text = report_text(reports.result(args, envelope))
        decision = "EXECUTE"
    except ToolProblem as error:
        text, decision = str(error), "REJECT"
    except Exception:
        text, decision = "原站报表查询未完成，请核对账号及原站状态。", "REJECT"
    receipt = ActionDecision(action_id=_READ.action_id, effect="read", decision=decision,
                             action_title=_READ.title, arguments=args)
    return SidecarResult(text, calls, decisions=(receipt,),
                         audit_error_code=None if decision == "EXECUTE" else "REPORT_QUERY_FAILED")
