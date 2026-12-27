"""Decode only Feishu's v2 card.action.trigger; acknowledge after scheduling/receipt."""
from __future__ import annotations

from collections.abc import Mapping

OK = {"toast": {"type": "info", "content": "已受理，请在原卡片查看结果。"}}
IGNORED = {"toast": {"type": "warning", "content": "请在本人原私聊中使用最新开单卡。"}}


def _get(item, name):
    return item.get(name) if isinstance(item, Mapping) else getattr(item, name, None)


def fields(body, event_id):
    action, context = _get(body, "action"), _get(body, "context")
    value = _get(action, "value")
    if (not isinstance(value, dict) or not value.get("order_action") or _get(action, "tag") != "button"
            or _get(body, "host") not in {None, "", "im_message"}
            or _get(context, "chat_type") not in {None, "", "p2p"}):
        return None
    row = dict(event_id=event_id, sender_id=_get(_get(body, "operator"), "open_id"),
               chat_id=_get(context, "open_chat_id"), message_id=_get(context, "open_message_id"))
    if any(not isinstance(x, str) or not x.strip() or len(x) > 191 for x in row.values()):
        return None
    if not row["sender_id"].startswith("ou_") or not row["chat_id"].startswith("oc_"):
        return None
    if set(value) - {"id", "version", "order_action", "page", "choice", "offer"}:
        return None
    return {**row, "value": value, "form": _get(action, "form_value") or {}}


def webhook(body, event_id):
    from feishu.message_handler import _schedule_local_task
    from feishu.order_channel import dispatch

    row = fields(body, event_id)
    if row:
        _schedule_local_task(dispatch(row))
    return OK if row else IGNORED


def sdk(event, *, receiver=None):
    from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

    row = fields(event.event, _get(event.header, "event_id"))
    if row:
        if receiver is not None:
            receiver.receive(event, "order_card")
        else:
            from feishu.message_handler import _submit_with_future_callback
            from feishu.order_channel import dispatch

            _submit_with_future_callback(dispatch(row))
    return P2CardActionTriggerResponse(OK if row else IGNORED)
