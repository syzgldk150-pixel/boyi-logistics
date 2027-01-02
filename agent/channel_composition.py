"""Bind the message channels for exactly one running Agent."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

from feishu.bot import (
    bind_agent_runtime, gateway_enabled, start_feishu_ws, stop_feishu_ws, websocket_delivery_unverified,
    websocket_enabled,
)
from feishu.gateway_inbox import Inbox
from feishu.gateway_reader import Reader
from feishu.message_handler import (
    bind_automation_project_entrypoints, bind_feishu_binding_runtime, bind_service_v2_feishu_dispatcher,
)
from feishu.text_delivery import warm_reply_sdk
from shared.async_work import drain_future, drain_thread
from wechat_bot_composition import WeChatBotRuntime


def bind_dispatchers(stack: AsyncExitStack, entrypoints, bindings, dispatcher) -> None:
    for bind, value in (
        (bind_automation_project_entrypoints, entrypoints),
        (bind_feishu_binding_runtime, bindings),
        (bind_service_v2_feishu_dispatcher, dispatcher),
    ):
        bind(value)
        stack.callback(bind, None)


async def start_channels(stack: AsyncExitStack, runtime, pool, identities, *, prepare_only=False,
                         candidate=False, agent_lease=None) -> WeChatBotRuntime:
    if candidate and (not prepare_only or websocket_delivery_unverified()):
        raise RuntimeError("Cannot prove Feishu delivery safety before candidate activation")
    bind_agent_runtime(runtime, asyncio.get_running_loop())
    stack.callback(bind_agent_runtime, None)
    if not candidate and websocket_enabled():
        stack.push_async_callback(stop_feishu_ws)
        await start_feishu_ws(runtime)
    wechat = WeChatBotRuntime(connect=pool, lease_connect=pool.unpooled, identities=identities, agent_lease=agent_lease)
    stack.push_async_callback(wechat.stop)
    if prepare_only:
        if not await wechat.channel.prepare_for_activation():
            raise RuntimeError("WeChat consumer lease unavailable for managed Agent")
    else:
        wechat.start()
    return wechat


async def prepare_gateway(stack: AsyncExitStack, runtime, pool, lease) -> Reader | None:
    if not gateway_enabled():
        return None
    reader = Reader(Inbox.configured(), pool, lease, runtime)
    await drain_thread(reader.check)
    warmup = asyncio.create_task(drain_thread(warm_reply_sdk), name="feishu-reply-sdk-warmup")
    stack.push_async_callback(drain_future, warmup)
    stack.push_async_callback(reader.stop)
    return reader
