"""Bind the message channels for exactly one running Agent."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

from feishu.bot import bind_agent_runtime, start_feishu_ws, stop_feishu_ws, websocket_enabled
from feishu.message_handler import (
    bind_automation_project_entrypoints, bind_feishu_binding_runtime, bind_service_v2_feishu_dispatcher,
)
from wechat_bot_composition import WeChatBotRuntime


def bind_dispatchers(stack: AsyncExitStack, entrypoints, bindings, dispatcher) -> None:
    for bind, value in (
        (bind_automation_project_entrypoints, entrypoints),
        (bind_feishu_binding_runtime, bindings),
        (bind_service_v2_feishu_dispatcher, dispatcher),
    ):
        bind(value)
        stack.callback(bind, None)


async def start_channels(stack: AsyncExitStack, runtime, pool, identities) -> WeChatBotRuntime:
    bind_agent_runtime(runtime, asyncio.get_running_loop())
    stack.callback(bind_agent_runtime, None)
    if websocket_enabled():
        stack.push_async_callback(stop_feishu_ws)
        await start_feishu_ws(runtime)
    wechat = WeChatBotRuntime(connect=pool, lease_connect=pool.unpooled, identities=identities)
    stack.push_async_callback(wechat.stop)
    wechat.start()
    return wechat
