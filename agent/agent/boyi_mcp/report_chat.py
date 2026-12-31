"""Deterministic Console assistant queries over the same tools used on the private endpoint."""
from __future__ import annotations

import asyncio
from datetime import date
import re
from time import monotonic

from agent.agent_actions.spec import ActionSpec
from agent.boyi_mcp import ToolProblem, bill_reconciliation, prepayment
from agent.boyi_mcp.report_filters import ACCOUNTS_BY_NAME, PLATFORMS_BY_NAME, period_args
from agent.harness.sidecar import SidecarResult
from shared.agent_action_audit import ActionDecision
from shared.finance.platform_bills import BILL_CHECK_BUDGET, bill_check_query
from shared.identity_permissions import in_private_chat

_BILLS = ActionSpec(action_id="finance.prepayment", title="原站预付款账单", effect="read", capability="finance.read")
_IGNORE = re.compile(r"查询一下|查一查|查一下|查询|查看|查下|查|看看|请|帮我|麻烦|我想|三个平台|三平台|所有平台|全部平台|"
                     r"全平台|各平台|各账号|所有账号|全部账号|各个账号|今天的|的|预付款|对账单|账单|收支|汇总|当前|余额|明细|"
                     r"流水|情况|多少|按|结算日期|账单日期|交易|[，。！？?！、,：:]")
_BRANCH = re.compile(r'分部\s*(?:名称|编码)?\s*[:：]?\s*(?:“([^”\r\n]{1,64})”|"([^"\r\n]{1,64})"|([A-Za-z0-9][A-Za-z0-9_-]{0,63}))')
_HELP = "请说明要查询的预付款账号和日期，例如“查询今天的预付款账单”或“查询昨天融辉大祥站的预付款明细”。"


def bill_args(message: str, today: date):
    compact = re.sub(r"\s+", "", message).replace("大祥s", "大祥S")
    if "预付款" not in compact or not re.search("余额|账单|汇总|明细|流水|收支", compact):
        return None
    if re.search("不要|取消|不查|充值|付款给|提现|扣款操作|提交|转账|入账|发给|发送|删除|导入|如何|怎么", compact):
        raise ToolProblem("预付款助手只查询原站账单和余额，本次未执行操作。")
    # Extract before removing spaces or interpreting site names, so a branch is never rewritten.
    branch = _BRANCH.search(message)
    if branch:
        value = next(item for item in branch.groups() if item is not None)
        if not value.isprintable() or value != value.strip() or re.search("全部|所有|各[个]?(?:账号|平台)|三[个]?平台|全平台", compact):
            raise ToolProblem("一次只查一个韵达分部，请提供准确的分部名称或编码。")
        compact = re.sub(r"\s+", "", message[:branch.start()] + message[branch.end():])
    head = re.search("一级网点|一级", compact)
    if head:
        if branch or re.search("全部|所有|各[个]?(?:账号|平台)|三[个]?平台|全平台|余额", compact):
            raise ToolProblem("请单独指定韵达一级网点或一个分部。")
        compact = compact[:head.start()] + compact[head.end():]
    compact, args = period_args(compact, today)
    for name, key in PLATFORMS_BY_NAME.items():
        if name in compact:
            if "platform" in args:
                raise ToolProblem("请指定一个平台，或说“全部平台”分账号查询。")
            args["platform"] = key
            compact = compact.replace(name, "", 1)
    if head:
        if args.get("platform") != "yunda":
            raise ToolProblem("请明确要查询的韵达一级网点。")
        args["account_id"], = prepayment.bill_account_ids("yunda")
    for name, key in ACCOUNTS_BY_NAME.items():
        if name in compact:
            if args.get("platform", "ronghui") != "ronghui" or "account_id" in args:
                raise ToolProblem("账号与平台不匹配，请核对。")
            compact = compact.replace(name, "", 1)
            args.update(account_id=key, platform="ronghui")
    if branch:
        if args.get("platform") != "yunda":
            raise ToolProblem("请明确指定韵达和一个分部，例如“查韵达分部编码201的预付款账单”。")
        args["branch"] = value
        args["account_id"], = prepayment.bill_account_ids("yunda")
    daily = re.search("按天|按日|逐日", compact)
    if daily:
        if args.get("platform") != "yunda" or re.search("余额|明细|流水", compact):
            raise ToolProblem("按天汇总仅适用于韵达，请与余额、逐笔明细分开查询。")
        compact = compact[:daily.start()] + compact[daily.end():]
        args["action"] = "daily"
        args["account_id"], = prepayment.bill_account_ids("yunda")
    elif "余额" in compact:
        if re.search("明细|流水|账单|汇总", compact):
            raise ToolProblem("请分别查询当前余额和按日账单。")
        args["action"] = "balance"
        if "date_from" in args and args["date_from"] == args["date_to"] == today.isoformat():
            args.pop("date_from")
            args.pop("date_to")
    elif re.search("明细|流水", compact):
        args["action"] = "detail"
        if args.get("platform") in {"yunda", "best"}:
            args["account_id"], = prepayment.bill_account_ids(args["platform"])
    if head and "action" not in args:
        args["head_only"] = True
    if "账单日期" in compact or "结算日期" in compact:
        if "账单日期" in compact and "结算日期" in compact:
            raise ToolProblem("请选择结算日期或账单日期中的一种。")
        args["date_type"] = "FINANCE_DATE" if "账单日期" in compact else "BALANCE_DATE"
        compact = compact.replace("账单日期", "").replace("结算日期", "")
    page = re.search(r"第([1-9][0-9]{0,3})页", compact)
    if page:
        args["page"] = int(page[1])
        compact = compact.replace(page[0], "", 1)
    if _IGNORE.sub("", compact):
        raise ToolProblem(_HELP)
    prepayment._scope(args, today)
    return args


def check_args(text, today):
    """Return one account for reconciliation. Never broaden an ambiguous request to all sites."""
    if re.search("全部|所有|各[个]?(?:账号|平台)|三[个]?平台|全平台|导出|保存|逐日|按日|按天|余额|第[0-9]+页", text):
        raise ToolProblem("逐笔核对仅限单个账单账号和日期范围，不能指定页码、余额或导出。")
    args = bill_args(text, today)
    if not args or args.pop("action", "summary") not in ("summary", "detail") or "page" in args:
        raise ToolProblem("请说明要核对的账号和预付款账单日期。")
    if args.get("platform") == "best":
        args["account_id"], = prepayment.bill_account_ids("best")
    if ("account_id" not in args
            or args.get("platform") == "yunda" and "branch" not in args and not re.search("一级", text)):
        raise ToolProblem("请指定一个融辉网点、韵达一级、一个韵达分部或百世，例如“核对今天韵达一级的预付款账单”。")
    args.pop("head_only", None)
    prepayment._scope({**args, "action": "detail"}, today)
    return args


def check_text(result):
    name = result["account"]
    if result["platform"] == "ronghui":
        name = "融辉 " + name
    if "branch" in result:
        name = f"韵达分部 {result['branch']}（{result['branch_code']}）"
    dates = result["date_from"]
    if dates != result["date_to"]:
        dates += " 至 " + result["date_to"]
    lines = [f"{name} · {dates} · {result['date_basis']}", f"原站汇总复查于 {result['summary_checked_at']}（北京时间）"]
    if result["status"] == "no_data":
        lines.append("无数据。")
    else:
        lines.append(f"核对通过，共 {result['verified_rows']} 笔，{result['pages']} 页，分类和净额一致（元）。")
        for label, key in (("逐笔合计", "detail_totals"), ("原站汇总", "summary_totals")):
            totals = result[key]
            lines.append(f"{label}　收入 {totals['income']}　支出 {totals['expense']}　净额 {totals['net']}")
    if result.get("summary_only_zero"):
        lines.append(f"另有 {result['summary_only_zero']} 个零金额分类没有明细。")
    if result.get("offset_groups"):
        lines.append(f"其中 {result['offset_groups']} 个费用分类有实际收支，逐笔相抵后净额为 0。")
    if result.get("notice"):
        lines.append(result["notice"])
    lines.append("仅核对原站数据，未生成文件，未记账。")
    return "\n".join(lines)


def bill_text(report):
    balance = report["action"] == "balance"
    period = "" if balance else report["date_from"]
    if period and period != report["date_to"]:
        period += " 至 " + report["date_to"]
    title = "预付款按天汇总" if report["action"] == "daily" else "预付款账单"
    lines = ["当前预付款余额（元）" if balance else f"{period} {title}（北京时间，元）"]
    for scope in report["accounts"]:
        p = scope["platform"]
        label = ("融辉 " if p == "ronghui" else "") + scope["account"]
        if "branch" in scope:
            label = "韵达分部 " + scope["branch"]
        elif p == "yunda" and balance:
            label = "韵达二级网点"
        label += f" · {scope['date_basis']}"
        if scope["status"] != "failed":
            label += f" · 读取于 {scope['fetched_at']}"
        if scope["status"] == "failed":
            lines.append(f"{label}　查询失败，{scope['reason']}")
        elif scope["status"] == "no_data":
            lines.append(f"{label}　无数据")
        elif scope.get("totals"):
            amounts = scope["totals"]
            if p == "yunda":
                label += " · 按费用项目抵扣后"
            lines.append(f"{label}　收入 {amounts['income']}　支出 {amounts['expense']}　净额 {amounts['net']}")
        else:
            lines.append(f"{label}　第 {scope['page']} 页，共 {scope['total']} 条")
            columns = scope["columns"]
            if balance:
                keys = {"TOTAL_BALANCE", "CUR_MONEY", "CONFIRM_MONEY", "branch_name", "uses_amount", "amount",
                        "freezing_amount", "licensees", "money", "receiveMoney", "deposit"}
                columns = [c for c in columns if c["field"] in keys]
            for r in scope["rows"]:
                lines.append("　".join(f"{c['title']} {r[c['field']]}" for c in columns
                                      if r.get(c["field"]) not in (None, "")))
            if scope.get("has_more"):
                lines.append("还有后续明细，可用相同条件指定下一页。")
    if not report["complete"]:
        lines.append("有查询未完成，失败项没有计入其他账号。")
    if report["action"] in ("summary", "daily"):
        if any(scope["platform"] == "yunda" and any(r["income"] == r["expend"] == ""
                                                    for r in scope.get("rows", ())) for scope in report["accounts"]):
            lines.append("韵达有分类净额为 0，原表的收支两栏均留空。该分类可能有相互抵消的流水。")
        lines.append("原站汇总和流水可能在不同时间更新。本次汇总未与明细逐笔核对。")
    lines.append("数据来自本次原站查询。分部与一级网点单列，明细可在对应平台账单页查询和导出。")
    return "\n".join(lines)


def reply(actor, message, request_id, *, business_actions, handbook_provider, today):
    if (getattr(getattr(actor, "actor_type", None), "value", "") != "console_admin"
            or getattr(actor, "authenticated_by", None) != "mysql_admin_session"):
        return None
    if "预付款" not in message:
        from agent.boyi_mcp.page_chat import page_reply

        return page_reply(actor, message, request_id, business_actions, handbook_provider, today)
    target = bill_check_query(message)
    verifying = target is not None
    try:
        args = check_args(target, today) if verifying else bill_args(message, today)
    except ToolProblem as exc:
        return SidecarResult(str(exc), 0)
    if args is None:
        return None
    if not business_actions or not in_private_chat():
        return SidecarResult("请在本人的后台助手中查询预付款账单。", 0, audit_error_code="PRIVATE_CHAT_ONLY")
    turn = business_actions.turn(actor, request_id)
    calls = 0
    deadline = monotonic() + BILL_CHECK_BUDGET

    def check():
        if verifying and monotonic() >= deadline:
            raise TimeoutError
        decision = business_actions.gateway.decide(
            _BILLS, actor=actor, arguments={}, message=message,
            handbook=handbook_provider() if handbook_provider else None,
        )
        if decision.decision != "EXECUTE" or not business_actions.can_read_prepayment(actor):
            raise ToolProblem(decision.reason or "当前身份没有查询原站账单的权限。")

    async def read(params):
        nonlocal calls
        check()
        calls += 1
        return turn.read_prepayment(params)

    async def collect(params):
        if verifying and monotonic() >= deadline:
            raise TimeoutError
        data = await prepayment.collect(params, read, today=today)
        if verifying and monotonic() >= deadline:
            raise TimeoutError
        return data

    try:
        if verifying:
            report = asyncio.run(bill_reconciliation.verify(args, collect, today=today))
            check()
            text, success = check_text(report), True
        else:
            report = asyncio.run(collect(args))
            check()
            text, success = bill_text(report), report["complete"]
        decision = "EXECUTE"
    except TimeoutError:
        text, success, decision = "本次预付款查询超时，未能核对，请缩短日期范围。", False, "REJECT"
    except (ToolProblem, bill_reconciliation.BillCheckError) as exc:
        text, success, decision = str(exc), False, "REJECT"
    except Exception:
        text, success, decision = "原站预付款查询暂不可用，请稍后核对。", False, "REJECT"
    receipt = ActionDecision(action_id=_BILLS.action_id, effect="read", decision=decision,
                             action_title=_BILLS.title, arguments={**args, "action": "reconcile"} if verifying else args)
    return SidecarResult(text, calls, decisions=(receipt,), audit_error_code=None if success else "BILL_QUERY_FAILED")
