"""Shared deterministic read shortcuts, before either channel calls the model."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from time import monotonic
from uuid import NAMESPACE_URL, uuid5

from agent.boyi_mcp import ToolProblem, report_chat
from agent.boyi_mcp.queries import project_tracking, query_failure
from agent.direct_tool_router import (
    BUSINESS_FINANCE_WRITE_RE, business_finance_request_from_text,
    business_operations_request_from_text, direct_tool_request_from_text,
    format_business_operations_summary_reply, format_tool_reply, parse_login_send_code_session,
)
from agent.harness.sidecar import SidecarResult
from agent.transport_intents import parse_transport_intent, reply_transport_intent
from agent.transport_shortcuts import TransportShortcut, parse_transport_shortcut

_BATCH_SECONDS = 25
_SIGNED = {"已签收", "签收", "正常签收"}
_SIGN_STATES = _SIGNED | {"拒签", "未签收", "签收失败", "异常签收"}
_STOP_BATCH = ("PERMISSION_DENIED", "PRIVATE_CHAT_ONLY", "TOOL_DISABLED", "AUTH_REQUIRED",
               "AUTH_PENDING_CODE", "BLOCKED_LOGIN", "ACCOUNT_DISABLED", "ACCOUNT_NOT_FOUND",
               "ACCOUNT_BINDING_INVALID", "BUSINESS_PERMISSION_REQUIRED", "TRUSTED_CONSOLE_ACTOR_REQUIRED",
               "PLATFORM_UNREACHABLE", "QUERY_TIMEOUT")


def _scan_time(value: str | None) -> datetime:
    if not value:
        raise ValueError("未提供扫描时间")
    # The closed projection already checked syntax; normalize variable-width
    # dates before sorting and reject impossible calendar values.
    raw = value.replace("/", "-").replace("T", " ").split(".")[0]
    return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S" if raw.count(":") == 2 else "%Y-%m-%d %H:%M")


def _tracking_summary(data, params, sign_status):
    projected = project_tracking(data, params)
    if projected["data_status"] == "no_data":
        return "平台未查到该单号。"
    if not projected["scans"]:
        return "暂无扫描记录，无法判断是否签收。"
    try:
        timestamps = [_scan_time(row["time"]) for row in projected["scans"]]
    except ValueError:
        raise ToolProblem("扫描时间不完整或无效，无法确定最新轨迹。") from None
    newest = max(timestamps)
    latest = [i for i, when in enumerate(timestamps) if when == newest]
    states = {(projected["scans"][i]["station"], projected["scans"][i]["status"]) for i in latest}
    if len(states) != 1:
        raise ToolProblem("同一时间有不同扫描记录，请在原平台核实。")
    station, status = states.pop()
    if status and len(status) > 32:
        status = None
    if status in _SIGNED:
        if projected["latest_status"] and projected["latest_status"] not in _SIGNED:
            raise ToolProblem("签收状态与最新扫描不一致，请在原平台核实。")
        # Some carriers infer the scan type from free text, including notices
        # and reversals. Only report an unambiguous scan, never proof of delivery.
        if any(any(word in str(data["route_rows"][i].get("description") or "")
                   for word in ("未签", "待签", "拒签", "应签", "异常", "撤销", "取消", "失败", "预计"))
               for i in latest):
            raise ToolProblem("签收信息有冲突，请在原平台核实。")
    text = " ".join(part for part in (f"{newest:%Y-%m-%d %H:%M:%S}", station, status or "状态待核实") if part)
    if sign_status and status not in _SIGN_STATES:
        text += "，无法据此确认签收"
    return f"最新扫描 {text}。"


def _read_result(content, calls, success):
    return SidecarResult(content, calls, audit_error_code=None if success is True else "FIXED_QUERY_FAILED")


class ChatTextQueries:
    def __init__(self, reader, *, today=None, business_actions=None, handbook_provider=None):
        self.reader = reader
        self.business_actions = business_actions
        self.handbook_provider = handbook_provider
        self.today = today or (lambda: datetime.now(timezone(timedelta(hours=8))).date())

    def _transport(self, query: TransportShortcut, actor, request_id):
        if query.clarification:
            return SidecarResult(query.clarification, 0)
        deadline = monotonic() + _BATCH_SECONDS
        lines, calls, failed, stopped = [], 0, False, ""
        for index, ticket in enumerate(query.tickets, 1):
            label = f"{ticket.tracking_number}　"
            if stopped or monotonic() >= deadline:
                lines.append(label + (stopped or "未查询，本批等待时间已用完。"))
                failed = True
                continue
            key = request_id if len(query.tickets) == 1 else str(uuid5(NAMESPACE_URL, f"tracking:{request_id}:{index}"))
            params = ticket.params()
            calls += 1
            try:
                result = self.reader(actor, "track_waybill", params, key)
                if not isinstance(result, dict) or result.get("success") is not True or result.get("error"):
                    code = result.get("error_code") if isinstance(result, dict) else None
                    if code in _STOP_BATCH:
                        stopped = "未查询，本批已停止。"
                    raise query_failure(code)
                summary = _tracking_summary(result.get("data"), params, query.sign_status)
            except ToolProblem as exc:
                summary, failed = str(exc), True
            except (TimeoutError, ConnectionError):
                summary, failed, stopped = "查询超时或连接失败。", True, "未查询，本批已停止。"
            lines.append(label + summary)
        return _read_result("\n".join(lines), calls, not failed)

    def reply(self, actor, message, request_id):
        if (intent := parse_transport_intent(message)) is not None:
            return reply_transport_intent(intent, actor=actor, message=message, request_id=request_id,
                                          business_actions=self.business_actions, handbook_provider=self.handbook_provider)
        if any(word in message for word in ("预付款", "原站", "报表", "查询", "查", "看看", "列出")):
            result = report_chat.reply(
                actor, message, request_id, business_actions=self.business_actions,
                handbook_provider=self.handbook_provider, today=self.today(),
            )
            if result is not None:
                return result
        direct = direct_tool_request_from_text(message)
        if direct and not direct.get("automation_route_key"):
            name, params = direct["tool_name"], dict(direct["params"])
            result = direct.get("local_result")
            if result is None:
                result = self.reader(actor, name, params, request_id)
            return _read_result(format_tool_reply(name, result), int("local_result" not in direct), result.get("success"))
        if (query := parse_transport_shortcut(message)) is not None:
            return self._transport(query, actor, request_id)
        if parse_login_send_code_session(message):
            return SidecarResult("请在业务账号页面选择要登录的账号。飞书中也可以发送“登录”选择账号。", 0)
        # Writes remain installed-plugin selection; never reinterpret them as reads.
        if BUSINESS_FINANCE_WRITE_RE.search(message):
            return None
        operations = business_operations_request_from_text(message, today=self.today())
        finance = operations or business_finance_request_from_text(message, today=self.today())
        if finance is None:
            return None
        if finance.get("reply"):
            return SidecarResult(str(finance["reply"]), 0)
        params = dict(finance["params"])
        result = self.reader(actor, "query_business_finance", params, request_id)
        if operations is None or result.get("success") is not True:
            return _read_result(format_tool_reply("query_business_finance", result), 1, result.get("success"))
        operation_result = self.reader(actor, "query_automation_operations",
            {name: params[name] for name in ("start_date", "end_date")}, request_id)
        return _read_result(format_business_operations_summary_reply(result, operation_result), 2, operation_result.get("success"))
