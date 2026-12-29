"""An independently granted, create-only inbox. No business dispatch, quote or carrier dependency."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from agent.boyi_mcp import ToolProblem
from agent.boyi_mcp.draft_protocol import CREATE, NAMES, STATUS, TOOLS as TOOLS
from agent.orchestration.models import Actor, ActorType
from agent.waybill_order.contract import Caller, LABELS, REQUIRED, OrderError, draft_state
from agent.waybill_order.store import Orders, order_key
from agent.waybill_order.text import message_fields
from shared.async_work import drain_thread
from shared.automation_project_authorization import canonical_sha256
from shared.identity_permissions import AGENT, CONSOLE


def permitted(access):
    return bool(access and access.active and access.person_id
                and access.for_channel(AGENT).allows("business.query")
                and access.for_channel(CONSOLE).allows("waybill.write:operate")
                and access.for_channel(CONSOLE).allows("plugins.execute"))


@dataclass(frozen=True)
class Inbox:
    store: Orders
    client_id: str
    account_id: int
    person_id: str

    def allowed(self, access):
        return permitted(access) and access.person_id == self.person_id

    def _transfer(self, name, transfer_id, fields):
        actor = Actor(ActorType.MCP_CLIENT, self.client_id, authenticated_by="mcp_client", channel=AGENT)
        caller = Caller(self.person_id, actor, "mcp")
        request = canonical_sha256([self.client_id, self.account_id, transfer_id])
        key = order_key(caller, request)
        origin = {"channel": "mcp", "source": request}
        flags = {"transfer_id": transfer_id, "retry_allowed": False, "issued_by_agent": False,
                 "price_accepted": False, "submitted": False}
        if name == CREATE:
            try:
                self.store.create(caller, draft_state(fields, origin=origin), request)
            except OrderError:
                raise ToolProblem("本次交接资料与原记录不符，请只核对原交接编号。") from None
        # Separate read after commit. A failed read is never a missing record or permission to resend.
        row = self.store.find(caller, key)
        if row is None and name == STATUS:
            return {**flags, "status": "no_data", "message": "未查到本次交接记录，请核对原编号，不要重传。"}
        if (not row or row.get("id") != key or row.get("origin") != origin or row.get("kind") != "order"
                or type(row.get("version")) is not int or row["version"] < 1):
            raise RuntimeError("unverified handoff")
        flags.update(order_id=key, review_path="/ocr/boyi/frame#draft=" + key)
        if row["version"] != 1:
            return {**flags, "status": "handed_over",
                    "message": "本人记录已有更新，请在开单记录核对。未修改原记录。"}
        if (row.get("phase") != "draft" or row.get("selected") or row.get("quote") or row.get("manual_id")
                or not isinstance(row.get("fields"), dict) or not row["fields"]
                or (name == CREATE and row["fields"] != fields)):
            raise RuntimeError("unverified draft")
        return {**flags, "status": "draft_verified",
                "missing": [LABELS[k] for k in REQUIRED if not row["fields"].get(k)],
                "message": "本人草稿已回读。请在博益后台打开这票或在飞书机器人私聊发送「开单记录」。未向承运商提交。"}

    async def execute(self, name, arguments, access):
        if name not in NAMES or not self.allowed(access):
            raise ToolProblem("未获得本人草稿权限。")
        expected = {"transfer_id", "message"} if name == CREATE else {"transfer_id"}
        try:
            transfer_id = arguments["transfer_id"]
            if arguments.keys() != expected or str(UUID(transfer_id, version=4)) != transfer_id:
                raise ValueError
        except (KeyError, ValueError, AttributeError, TypeError):
            raise ToolProblem("请使用本票唯一的交接编号，不接受额外参数。") from None
        fields = None
        if name == CREATE:
            try:
                fields = message_fields(arguments["message"])["fields"]
            except OrderError as exc:
                raise ToolProblem(str(exc)) from None
            if not {"receiver_name", "receiver_phone", "receiver_address"} <= fields.keys():
                raise ToolProblem("请补齐一票收货人、完整手机和收件地址后再传草稿。")
        return await drain_thread(self._transfer, name, transfer_id, fields)
