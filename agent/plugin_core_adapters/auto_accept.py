"""Production ports for the auto-accept plugins (2026-12-03).

读待接单与接单复用消息中心同一段代码：融辉 ``monitoring_ronghui`` 订单管理查询、韵达
``monitoring_yunda`` 调拨件查询，接单走 ``customer_service_problem.run_once`` 的 ``process``
（``original_page_processing`` 重新读取、按原页检查、提交、读回）；提醒用登录提醒同一飞书推送目标。
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from agent.automation_plugins.auto_accept_handlers import ACCEPT_KINDS, AutoAcceptPorts, build_auto_accept_handler_map


def _read_pending(descriptor: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    from agent.tms_runtime import monitoring_ronghui, monitoring_yunda
    from agent.tms_runtime.monitoring import _open_session

    profile = descriptor["session_profile"]
    if descriptor["system"] == "ronghui":
        return monitoring_ronghui.pending_order_items_for_account(_open_session, profile, descriptor["account_id"])
    session = _open_session(profile)
    try:
        items = monitoring_yunda.pending_transfer_items(session)
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()
    # 消息中心按固定韵达账号标注条目；插件实例绑定的就是这个账号时才是同一来源。
    if any(str((item.get("actions") or {}).get("account_id") or "") != descriptor["account_id"] for item in items):
        raise ValueError("韵达调拨件只支持消息中心所用的韵达账号。")
    return items


def _notify(text: str) -> bool:
    from feishu.notify import send_auto_accept_notice

    return send_auto_accept_notice(text)


def build_production_auto_accept_handler_map(*, cursor_secret: bytes, describe_account: Callable[[str], Mapping[str, Any]],
                                             customer_action: Callable[[Mapping[str, Any]], Mapping[str, Any]]):
    def accept(descriptor: Mapping[str, Any], external_id: str) -> Mapping[str, Any]:
        return customer_action({
            "platform": descriptor["system"], "account_id": descriptor["account_id"],
            "account_label": descriptor["account_id"], "session_profile": descriptor["session_profile"],
            "action": "process", "kind": ACCEPT_KINDS[descriptor["system"]], "operation": "accept",
            "item": {"external_id": external_id}, "payload": {"automatic": True},
        })

    return build_auto_accept_handler_map(
        AutoAcceptPorts(describe_account=describe_account, read_pending=_read_pending, accept=accept, notify=_notify),
        cursor_secret=cursor_secret,
    )


__all__ = ["build_production_auto_accept_handler_map"]
