"""Only a verified Feishu P2P message can create an order card or an order index."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import logging
import re
from uuid import NAMESPACE_URL, uuid5

from agent.waybill_order.contract import OrderError, clean_fields, quote_inputs
from agent.waybill_order.store import CHANGED
from agent.waybill_order.text import message_fields, needs_payment_review
from feishu.order_card import ENTRY, TRIAL, form_block, index_card, order_card
from shared.identity_permissions import chat_scope

logger = logging.getLogger("agent.feishu")
PRIVATE_ONLY = "开单只限已绑定的飞书机器人私聊，请在私聊发送“开单”。"
COMMAND = re.compile(r"^/?(?:开单记录|继续开单|转为开单|(?:确认价格并)?正式开单|确认开单|开单)(?=$|[\s：:，,])")
_channel = None


def bind(channel):
    global _channel
    _channel = channel


def _object(raw):
    try:
        data = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


async def _reply(chat_id, text):
    from feishu.message_handler import _reply_text

    await _reply_text(chat_id, text, reply_type="order_help")


async def route_message(*, msg_type, chat_type, chat_id, sender_id, raw_content, event_id, message_id):
    from feishu.message_handler import _extract_text

    text = _extract_text(raw_content) if msg_type == "text" else ""
    explicit = COMMAND.match(text)
    if not explicit and msg_type != "image":
        return False
    if (chat_type != "p2p" or not chat_id or not sender_id or sender_id.startswith("wechat:")
            or not message_id or not event_id):
        if explicit and chat_id:
            await _reply(chat_id, PRIVATE_ONLY)
        return bool(explicit)
    if not _channel:
        if explicit:
            await _reply(chat_id, "开单服务尚未启用。")
        return bool(explicit)
    try:
        source = {"message_id": message_id}
        if msg_type == "image":
            source["image_key"] = _object(raw_content).get("image_key")
            if not isinstance(source["image_key"], str) or not source["image_key"]:
                await _reply(chat_id, "图片消息不完整，请重新发一张原图。")
                return True
        try:
            caller = await _channel.tools.access.private(sender_id, chat_id, source=source)
        except OrderError:
            if explicit:
                raise
            # The original screenshot-only command has its own independent permission check.
            return False
        logger.info("飞书入站 chat=%s type=%s pending=none route=waybill_order", chat_id, msg_type)
        if explicit and explicit.group().lstrip("/") not in {"开单", "开单记录", "继续开单"}:
            await _reply(chat_id, "请在本人原卡片上操作。文字消息不会确认或提交运单。")
            return True
        if msg_type == "image":
            await _channel.image(caller)
        elif explicit.group().lstrip("/") == "开单":
            await _channel.start(caller, text[explicit.end():].lstrip("：:,， \n"))
        else:
            await _channel.recent(caller)
    except OrderError as exc:
        await _reply(chat_id, str(exc))
    except Exception as exc:
        logger.warning("私聊开单未完成，错误类别=%s", type(exc).__name__)
        await _reply(chat_id, "开单服务暂时不可用，请先发送“开单记录”查看原单。")
    return True


def _fields(form, view):
    reason = form_block(view)
    if reason:
        raise OrderError(reason)
    allow = TRIAL if view["kind"] == "inquiry" else ENTRY
    if not isinstance(form, dict) or not form or set(form) - set(allow):
        raise OrderError("卡片表单无效，请刷新原卡后重试。")
    # Some clients omit untouched optional controls. Never erase an unseen field.
    values = {**view["fields"], **form}
    if "receipt_required" in form:
        raw = form["receipt_required"]
        if raw in ("是", "否"):
            values["receipt_required"] = raw == "是"
        elif raw == "":
            values.pop("receipt_required")
        else:
            raise OrderError("需要回单一栏请填写“是”或“否”。")
    return clean_fields(values)


def _enough(fields, trial):
    try:
        quote_inputs(fields, trial=trial)
        return True
    except OrderError:
        return False


class OrderChannel:
    def __init__(self, tools, cards, screenshots, download):
        self.tools, self.cards = tools, cards
        self.screenshots, self.download = screenshots, download
        self.store = tools.workflow.store

    async def _publish(self, caller, view, event_id, *, hint=""):
        await self.tools.access.authorize(caller, "status")
        await self.cards.send(caller, order_card(view, hint=hint), event_id, [view["id"]])

    async def recent(self, caller):
        event = caller.source["message_id"]
        index = await self.tools.private(caller, {"action": "list"}, event)
        items = index["items"]
        if not items:
            await _reply(caller.chat_id, "暂无开单记录。发送“开单”即可填写第一票。")
            return
        await self.cards.send(caller, index_card(items), event, [row["id"] for row in items], "index")

    async def start(self, caller, text):
        fields, hint = {}, ""
        if text:
            try:
                parsed = message_fields(text)
                fields = parsed["fields"]
                if parsed["check_service"]:
                    hint = "原文要求送货上门，请核对服务范围和加收条件。"
            except OrderError as exc:
                hint = str(exc)
        event = caller.source["message_id"]
        if needs_payment_review(text):
            caller = replace(caller, source={**caller.source, "payment_review": True})
        view = await self.tools.private(caller, {"action": "start", "fields": fields}, event)
        if (view["version"] == 1 and view["phase"] == "draft" and view["kind"] == "order"
                and _enough(fields, False) and not view.get("review_reason")):
            view = await self.tools.private(caller, {"action": "quote", "id": view["id"],
                                            "version": view["version"], "fields": fields}, event)
        await self._publish(caller, view, event, hint=hint)

    async def image(self, caller):
        event = caller.source["message_id"]
        fields, hint, ready = {}, "", False
        try:
            image = await asyncio.to_thread(self.download, event, caller.source["image_key"])
            reading = await self.screenshots.extract(str(uuid5(NAMESPACE_URL, event)), image,
                                                     actor_id=caller.actor.actor_id)
            fields = clean_fields({k: reading[src] for k, src in (("receiver_address", "address"),
                                  ("weight_kg", "weight_kg"), ("volume_m3", "volume_m3")) if reading.get(src)})
            if reading.get("doubts"):
                hint = "图片中有多种读法，请对照原图核实地址、重量和体积，再查价。"
            elif not _enough(fields, True):
                missing = [title for key, title in (("receiver_address", "收件地址"), ("weight_kg", "重量"))
                           if not fields.get(key)]
                hint = "请核对这张图的" + ("、".join(missing) or "地址和计量单位") + "。"
            else:
                ready = True
        except Exception:
            hint = "这张图未能识别，请手填询价资料或重新发送图片。"
        view = await self.tools.private(caller, {"action": "start", "fields": fields}, event)
        if ready and view["version"] == 1 and view["kind"] == "inquiry":
            view = await self.tools.private(caller, {"action": "quote", "id": view["id"],
                                            "version": view["version"], "fields": fields}, event)
        await self._publish(caller, view, event, hint=hint)

    async def _show(self, caller, view, *, hint="", edit=False, page=0):
        await self.tools.access.authorize(caller, "status")
        await self.cards.patch(caller, order_card(view, hint=hint, edit=edit, page=page))

    async def notify(self, caller, view):
        target = await asyncio.to_thread(self.store.card_target, caller, view["id"])
        if not target:
            return
        with chat_scope("private"):
            sender, chat, message = target
            owner = await self.tools.access.private(sender, chat, message_id=message)
            if owner.person_id != caller.person_id:
                raise OrderError("原飞书账号绑定已变化。")
            latest = await self.tools.private(owner, {"action": "status", "id": view["id"]},
                                              f"console-{view['version']}")
            await self._show(owner, latest)

    async def callback(self, *, sender_id, chat_id, message_id, event_id, value, form):
        caller = await self.tools.access.private(sender_id, chat_id, message_id=message_id)
        key, version, op = value.get("id"), value.get("version"), value.get("order_action")
        if op == "open":
            view = await self.tools.private(caller, {"action": "open", "id": key}, event_id)
            return await self._publish(caller, view, event_id)
        status = {"action": "status", "id": key}
        current = await self.tools.private(caller, status, event_id)
        if op == "status":
            return await self._show(caller, current)
        if version != current["version"] or type(version) is not int:
            return await self._show(caller, current, hint=CHANGED)
        if op in {"edit", "page"}:
            page = value.get("page", 0)
            return await self._show(caller, current, edit=op == "edit", page=page if type(page) is int else 0)
        params = {"action": op, "id": key, "version": version}
        hint = ""
        try:
            if op in {"save", "quote", "reprice"}:
                raw = current["fields"] if op == "reprice" else _fields(form, current)
                params.update(action="quote" if op == "reprice" else op, fields=raw)
                if params["action"] == "quote" and not _enough(raw, current["kind"] == "inquiry"):
                    params["action"] = "save"
                    hint = "请补齐有效收件地址、重量" + ("。" if current["kind"] == "inquiry" else "和实际体积。")
            elif op == "convert" and form:
                if current["kind"] != "inquiry":
                    raise OrderError("请使用最新询价卡。")
                params["fields"] = _fields(form, current)
            elif op == "service":
                params["choice"] = value.get("choice")
            elif op in {"select", "confirm"}:
                params["offer"] = value.get("offer")
            elif op not in {"convert", "reconcile"}:
                raise OrderError("请使用最新开单卡上的操作。")
            updated = await self.tools.private(caller, params, event_id)
        except OrderError as exc:
            updated = await self.tools.private(caller, status, event_id)
            hint = str(exc)
        await self._show(caller, updated, hint=hint)


async def dispatch(fields):
    if not _channel:
        return
    with chat_scope("private"):
        try:
            await _channel.callback(**fields)
        except Exception as exc:
            # Never send an error (or customer fields) to an unverified callback target.
            logger.warning("开单卡未完成，错误类别=%s", type(exc).__name__)
