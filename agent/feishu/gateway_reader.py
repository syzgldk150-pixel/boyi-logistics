"""Read-only release probes and the active Agent's Feishu delivery loop."""
from __future__ import annotations

from agent.channel_reader import ChannelReader
from feishu import bot
from feishu.gateway_inbox import GatewayUnavailable, Inbox
from agent.channel_inbox import Snapshot


def observe(cursor, inbox: Inbox) -> Snapshot:
    if bot.websocket_delivery_unverified():
        raise GatewayUnavailable("Two Feishu ingress modes configured")
    return inbox.observe_owner(cursor, bot._LEASE_NAME)


def blockers(cursor) -> dict[str, int]:
    if not bot.gateway_enabled():
        return {}
    try:
        state = observe(cursor, Inbox.configured())
    except Exception:
        return {"feishu_gateway_unverified": 1}
    return {"feishu_inbox_waiting": state.waiting, "feishu_inbox_unverified": state.unfinished}


async def dispatch(kind: str, fields: dict):
    from feishu import message_handler

    if kind == "message":
        message_handler.remember_chat_id(fields["chat_id"])
        await message_handler._handle_im_message_data(**fields)
    elif kind == "order_card":
        from feishu.order_channel import dispatch as dispatch_order
        await dispatch_order(fields)
    elif kind == "menu":
        await message_handler._handle_menu_action(**fields)
    else:
        raise GatewayUnavailable("Unexpected Feishu event type")


class Reader(ChannelReader):
    def __init__(self, inbox, pool, lease, runtime):
        super().__init__(inbox, pool, lease, name="feishu", observe=observe, deliver=dispatch,
                         connected=runtime.set_feishu_connected)
        self.runtime = runtime
