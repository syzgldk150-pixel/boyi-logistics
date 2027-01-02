"""Only signed Console sessions and verified Feishu private messages can reach this tool."""
from __future__ import annotations

import asyncio
from uuid import NAMESPACE_URL, uuid5

from agent.orchestration.models import Actor, ActorType
from agent.waybill_order.contract import INPUT, Caller, OrderError
from shared.identity_permissions import CONSOLE
from shared.mcp_execution import ToolRejected, ToolSet, call_request

OPERATION = "waybill-order"
TOOL = "business." + OPERATION


class Access:
    def __init__(self, identities, resolve_actor):
        self.identities, self.resolve_actor = identities, resolve_actor

    def _load(self, actor, channel):
        if channel == "console":
            if (actor.actor_type is not ActorType.CONSOLE_ADMIN or actor.authenticated_by != "mysql_admin_session"
                    or actor.channel == "agent"):
                raise OrderError("请使用本人后台登录会话。")
        elif (channel != "feishu" or actor.actor_type is not ActorType.FEISHU_USER
              or actor.authenticated_by != "feishu_admin_binding" or actor.actor_id.startswith("wechat:")):
            raise OrderError("请在已绑定的飞书机器人私聊中操作。")
        access = self.identities.for_actor(actor)
        if not access.active or not access.person_id or not access.for_channel(CONSOLE).allows("waybill.write:operate"):
            raise OrderError("当前人员未绑定、已停用或没有运单录入操作权限。")
        if not access.allows("plugins.execute"):
            raise OrderError("当前身份不允许执行报价插件。")
        return access

    async def console(self, principal):
        if (not isinstance(principal, dict) or principal.get("authenticated_by") != "mysql_admin_session"
                or principal.get("actor_type", "console_admin") != "console_admin"
                or principal.get("channel") not in {None, "", "console"}):
            raise OrderError("正式开单只接受本人后台登录会话或私聊卡片。")
        actor = Actor(ActorType.CONSOLE_ADMIN, str(principal["actor_id"]), roles=tuple(principal["roles"]),
                      authenticated_by="mysql_admin_session")
        access = await asyncio.to_thread(self._load, actor, "console")
        return Caller(access.person_id, actor, "console", super_admin=access.super_admin)

    async def private(self, sender, chat_id, *, message_id="", source=None):
        if not sender or not chat_id or sender.startswith("wechat:") or not (source or message_id):
            raise OrderError("飞书私聊身份或原始消息不完整。")
        actor = await asyncio.to_thread(self.resolve_actor, sender)
        if not isinstance(actor, Actor) or actor.actor_id != sender or "admin" not in actor.roles:
            raise OrderError("请先绑定本人飞书账号，并核对录单权限。")
        access = await asyncio.to_thread(self._load, actor, "feishu")
        return Caller(access.person_id, actor, "feishu", chat_id=chat_id, message_id=message_id,
                      super_admin=access.super_admin, source=source or {})

    async def authorize(self, caller, action):
        access = await asyncio.to_thread(self._load, caller.actor, caller.channel)
        if access.person_id != caller.person_id or caller.super_admin != access.super_admin:
            raise OrderError("身份已变更，请重新打开本人记录。")
        if action in {"switch", "compare", "report"} and not (caller.channel == "console" and access.super_admin):
            raise OrderError("仅后台超级管理员可切换或对比开单识别引擎。")
        if caller.channel == "feishu":
            if not caller.chat_id or action in {"estimate", "save_boyi", "switch", "settings", "recognize", "parse_text", "prefill", "compare", "report"}:
                raise OrderError("请使用飞书机器人私聊中的开单卡。")
            if action == "confirm" and (not caller.message_id or access.agent_level("plugins.execute") == "review"):
                raise OrderError("本人确认权限不足，请使用已授权的后台入口。")


class OrderTools:
    """Identical schema and workflow, separate unforgeable ingress contexts."""
    def __init__(self, access, workflow):
        self.access, self.workflow = access, workflow
        self.notify = None
        self.private_tools = ToolSet()
        self.private_tools.register(TOOL, self._private, schema=INPUT, description="飞书本人私聊开单卡片。")

    def register(self, business):
        business.register_call(OPERATION, self.console, schema=INPUT)

    async def console(self, params, principal, request_id, timeout_sec):
        try:
            caller = await self.access.console(principal)
            data = await self.workflow.run(caller, params, request_id)
            if self.notify and data.get("phase") != "quoting" and params["action"] in {"quote", "select", "confirm", "service", "reconcile"}:
                try:
                    await self.notify(caller, data)
                except Exception:
                    data["notification"] = "未能更新原飞书卡，可在本人私聊中刷新这票记录。"
            return {"ok": True, "data": data, "error": None}
        except OrderError as exc:
            return {"ok": False, "data": {}, "error": {"code": "ORDER_ACTION_BLOCKED", "message": str(exc)}}
        except Exception:
            return {"ok": False, "data": {}, "error": {"code": "ORDER_UNAVAILABLE",
                    "message": "开单记录暂时无法核实，请先刷新原单状态，不要重复提交。"}}

    async def _private(self, context, params):
        caller, request_id = context
        if caller.channel != "feishu" or {"manual", "manual_id", "auto_print", "financial_review"} & params.keys():
            raise OrderError("请在原会话中办理。")
        return await self.workflow.run(caller, params, request_id)

    async def private(self, caller, params, event_id):
        if not event_id or len(event_id) > 191:
            raise OrderError("缺少本次飞书操作标识。")
        request_id = str(uuid5(NAMESPACE_URL, f"feishu/{event_id}/{params['action']}"))
        try:
            return await self.private_tools.acall(call_request(TOOL, params), context=(caller, request_id))
        except ToolRejected:
            raise OrderError("开单卡资料格式无效，请核对输入。") from None
