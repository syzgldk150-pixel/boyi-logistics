"""Private interactive messages using the host's tracked Feishu SDK sender."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from uuid import NAMESPACE_URL, uuid5

from agent.waybill_order.contract import OrderError
from feishu import release_delivery

logger = logging.getLogger("agent.feishu")


def sdk_client():
    import lark_oapi as lark

    return (lark.Client.builder().app_id(os.getenv("FEISHU_APP_ID", ""))
            .app_secret(os.getenv("FEISHU_APP_SECRET", "")).timeout(15)
            .log_level(lark.LogLevel.CRITICAL).build())


def _content(card):
    return json.dumps(card, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Cards:
    def __init__(self, store, *, client=sdk_client):
        self.store = store
        self.client = client

    def _send(self, caller, card, event_id, order_ids, purpose):
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

        key = str(uuid5(NAMESPACE_URL, f"boyi/card/{event_id}/{purpose}"))
        body = (CreateMessageRequestBody.builder().receive_id(caller.chat_id).msg_type("interactive")
                .content(_content(card)).uuid(key).build())
        request = CreateMessageRequest.builder().receive_id_type("chat_id").request_body(body).build()
        response = self.client().im.v1.message.create(request)
        if not response.success() or not getattr(response.data, "message_id", None):
            return False
        for order_id in order_ids:
            self.store.bind_card(caller, order_id, response.data.message_id, purpose)
        return True

    def _patch(self, message_id, card):
        from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody

        body = PatchMessageRequestBody.builder().content(_content(card)).build()
        request = PatchMessageRequest.builder().message_id(message_id).request_body(body).build()
        return self.client().im.v1.message.patch(request).success()

    async def _tracked(self, method, *args):
        try:
            if await asyncio.to_thread(release_delivery.send_tracked, method, *args):
                logger.info("飞书回复类别=waybill_order_card")
                return
        except Exception as exc:
            logger.warning("飞书开单卡更新未确认，错误类别=%s", type(exc).__name__)
        raise OrderError("开单卡未能更新，请在本人私聊发送“开单记录”核对原单。")

    async def send(self, caller, card, event_id, ids, purpose="order"):
        await self._tracked(self._send, caller, card, event_id, ids, purpose)

    async def patch(self, caller, card):
        await self._tracked(self._patch, caller.message_id, card)
