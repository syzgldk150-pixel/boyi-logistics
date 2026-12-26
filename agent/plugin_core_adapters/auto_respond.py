"""Production ports for the work-order auto-respond plugins (2026-12-04).

读取复用消息中心同一段代码：融辉 ``monitoring_ronghui`` “收到工单 · 待响应”、韵达 ``monitoring_yunda``
“收到的待处理工单”；接单、响应走 ``customer_service_problem.run_once`` 的 ``process``
（``original_page_processing`` 重新读取、按原页检查、提交、读回）；提醒用登录提醒同一飞书推送目标。
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping

from agent.automation_plugins.auto_respond_handlers import RESPOND_SPECS, AutoRespondPorts, build_auto_respond_handler_map


def _read_pending(descriptor: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    from agent.tms_runtime import monitoring_ronghui, monitoring_yunda
    from agent.tms_runtime.monitoring import _open_session

    profile = descriptor["session_profile"]
    if descriptor["system"] == "ronghui":
        return monitoring_ronghui.pending_work_response_items_for_account(_open_session, profile, descriptor["account_id"])
    session = _open_session(profile)
    try:
        items = monitoring_yunda.pending_work_order_items(session)
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()
    # 消息中心按固定韵达账号标注条目；插件实例绑定的就是这个账号时才是同一来源。
    if any(str((item.get("actions") or {}).get("account_id") or "") != descriptor["account_id"] for item in items):
        raise ValueError("韵达工单只支持消息中心所用的韵达账号。")
    return items


def _notify(text: str) -> bool:
    from feishu.notify import send_auto_accept_notice

    return send_auto_accept_notice(text)


def build_production_auto_respond_handler_map(*, cursor_secret: bytes, describe_account: Callable[[str], Mapping[str, Any]],
                                              customer_action: Callable[[Mapping[str, Any]], Mapping[str, Any]],
                                              notify_wechat: Callable[[str], Awaitable[bool]] | None = None):
    def _process(descriptor: Mapping[str, Any], kind: str, operation: str, item: Mapping[str, Any],
                 payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return customer_action({
            "platform": descriptor["system"], "account_id": descriptor["account_id"],
            "account_label": descriptor["account_id"], "session_profile": descriptor["session_profile"],
            "action": "process", "kind": kind, "operation": operation, "item": dict(item), "payload": dict(payload),
        })

    def receive(descriptor: Mapping[str, Any]) -> Mapping[str, Any]:
        return _process(descriptor, "cssp", "receive_all", {"external_id": "receive"}, {})

    def respond(descriptor: Mapping[str, Any], reference: Mapping[str, str], text: str) -> Mapping[str, Any]:
        kind, operation = RESPOND_SPECS[descriptor["system"]]
        if descriptor["system"] == "ronghui":
            return _process(descriptor, kind, operation, reference, {"HANDLE_CONTENT": text, "automatic": True})
        # 韵达“立即响应”：外呼人按原页默认用投诉人（主程序按本次读到的详情填姓名电话）
        return _process(descriptor, kind, operation, {"external_id": reference["external_id"]},
                        {"contact": "complainant", "dealContent": text})

    return build_auto_respond_handler_map(
        AutoRespondPorts(describe_account=describe_account, read_pending=_read_pending, receive=receive,
                         respond=respond, notify=_notify, notify_wechat=notify_wechat),
        cursor_secret=cursor_secret,
    )


__all__ = ["build_production_auto_respond_handler_map"]
