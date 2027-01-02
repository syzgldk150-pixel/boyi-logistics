"""Send Feishu text using the SDK while retaining delivery and release accounting."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from functools import partial

from feishu import release_delivery
from shared.async_work import drain_thread

logger = logging.getLogger("feishu")


def warm_reply_sdk() -> None:
    # The independent gateway imports the SDK in a different process. Warm
    # only the client imports here, without opening a second WebSocket.
    started = time.monotonic()
    try:
        load_reply_sdk()
    except Exception:
        logger.warning("feishu reply SDK warmup failed")
    else:
        logger.info("feishu reply SDK warmup | sdk_ms=%d", (time.monotonic() - started) * 1000)


def load_reply_sdk():
    """Load the SDK without connecting, sending, or reading the app configuration."""
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

    return lark, CreateMessageRequest, CreateMessageRequestBody


def reply_text_sync(receive_id: str, text: str, receive_id_type: str = "chat_id", *,
                    timing: tuple[str, float] | None = None) -> bool:
    """同步发送文本，供主事件循环通过 to_thread 调用。"""
    entered = time.monotonic()
    lark, CreateMessageRequest, CreateMessageRequestBody = load_reply_sdk()
    loaded = time.monotonic()
    app_id = os.getenv("FEISHU_APP_ID", "")
    app_secret = os.getenv("FEISHU_APP_SECRET", "")

    builder = lark.Client.builder().app_id(app_id).app_secret(app_secret)
    if timing:
        # Bound each synchronous network request without abandoning or resending it.
        builder = builder.timeout(10.0)
    client = builder.build()

    body = CreateMessageRequestBody.builder() \
        .receive_id(receive_id) \
        .msg_type("text") \
        .content(json.dumps({"text": text}, ensure_ascii=False)) \
        .build()

    req = CreateMessageRequest.builder() \
        .receive_id_type(receive_id_type) \
        .request_body(body) \
        .build()

    confirmed = False
    try:
        resp = client.im.v1.message.create(req)
        confirmed = resp.success()
        if not confirmed:
            logger.error("发送消息失败: code=%s", resp.code)
        return confirmed
    finally:
        if timing:
            stage, queued = timing
            logger.info("feishu tracking | stage=%s | queue_ms=%d | sdk_ms=%d | send_ms=%d | confirmed=%s",
                        stage, (entered - queued) * 1000, (loaded - entered) * 1000,
                        (time.monotonic() - loaded) * 1000, confirmed)


async def send_text(receive_id: str, text: str, receive_id_type: str, *, reply_type: str, send) -> None:
    logger.info(
        "feishu outbound | receive_id=%s | receive_id_type=%s | reply_type=%s | chars=%d",
        receive_id,
        receive_id_type,
        reply_type,
        len(str(text or "")),
    )
    stage = {"tool_start:track_waybill": "progress", "tool_reply:track_waybill": "result"}.get(reply_type)
    if stage:
        send = partial(send, timing=(stage, time.monotonic()))
    # The progress task is already drained alongside the lookup. Keep the
    # result's sending thread in scope as well if its caller is cancelled.
    run = drain_thread if stage == "result" else asyncio.to_thread
    await run(release_delivery.send_tracked, send, receive_id, text, receive_id_type)
