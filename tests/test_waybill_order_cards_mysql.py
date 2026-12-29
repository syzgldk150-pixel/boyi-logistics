"""Real isolated order store / native card handlers. Network sends and recognizers are test doubles."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from agent.boyi_mcp.order_draft import CREATE, STATUS, Inbox
from agent.orchestration.models import Actor, ActorType
from agent.waybill_order.access import Access, OrderTools
from agent.waybill_order.contract import OrderError
from agent.waybill_order.ocr import Result
from agent.waybill_order.workflow import Workflow
from feishu import message_handler, order_channel
from feishu.order_channel import OrderChannel
from shared.identity_permissions import IdentityAccess, chat_scope
from tests.test_waybill_order_mysql import FIELDS, Platform, Quoter, pytestmark, store  # noqa: F401
from tests.test_waybill_platform_link_mysql import repository  # noqa: F401
from tests.test_waybill_source_coverage_mysql import database, manual_repository  # noqa: F401

PERSON = "same-person"
USER = "ou_fixture"
CHAT = "oc_fixture"
SESSION = {"actor_type": "console_admin", "actor_id": "7", "roles": ["admin"],
           "authenticated_by": "mysql_admin_session"}


def eid():
    return str(uuid4())


class Identity:
    current = IdentityAccess(active=True, person_id=PERSON, agent={"plugins.execute": "direct"},
                             console={"plugins.execute": "operate", "waybill.write": "operate"})

    def for_actor(self, actor):
        return self.current.for_channel("agent" if actor.actor_type is ActorType.FEISHU_USER else "console")

    def resolve(self, user):
        return Actor(ActorType.FEISHU_USER, user, ("admin",), authenticated_by="feishu_admin_binding")


def buttons(card):
    def scan(items):
        for item in items:
            if item["tag"] == "button":
                yield item["behaviors"][0]["value"]
            elif item["tag"] == "form":
                yield from scan(item["elements"])
    return list(scan(card["body"]["elements"]))


class Messages:
    def __init__(self, store):
        self.store, self.cards = store, {}

    async def send(self, caller, card, event_id, ids, purpose="order"):
        assert card["config"]["enable_forward"] is False
        assert caller.chat_id == CHAT and caller.actor.actor_id == USER
        key = f"om_card_{len(self.cards)}"
        self.cards[key] = card
        for order in ids:
            self.store.bind_card(caller, order, key, purpose)

    async def patch(self, caller, card):
        assert caller.message_id in self.cards
        self.cards[caller.message_id] = card

    def button(self, op, which=0):
        card = self.cards[f"om_card_{which}"]
        return next(x for x in buttons(card) if x["order_action"] == op)


class Screenshot:
    async def extract(self, key, image, *, actor_id):
        return {"address": "虚构市样本区甲路" + image.decode() + "号", "weight_kg": "36",
                "volume_m3": None, "doubts": ["读法不明"] if image == b"3" else []}


class OCR:
    def __init__(self):
        self.inputs = []

    def model(self, name):
        return "model-" + name

    def recognize(self, name, image):
        self.inputs.append((name, image))
        return Result({**FIELDS, "weight_kg": "999", "volume_m3": ""}, self.model(name), "")


class Prices(Quoter):
    async def fetch(self, caller, inputs, request_id):
        value = await super().fetch(caller, inputs, request_id)
        value.update(volume_defaulted="volume" not in inputs, volume=str(inputs.get("volume", "0.1")))
        return value


class ChannelCase:
    def __init__(self, store):
        self.identity = Identity()
        self.access = Access(self.identity, self.identity.resolve)
        self.messages, self.ocr, self.platform = Messages(store), OCR(), Platform()
        self.quoter, self.store = Prices(), store
        self.downloads = []

        def download(message, key):
            self.downloads.append((message, key))
            return key.encode()

        self.workflow = Workflow(store, self.quoter, {"yunda": self.platform}, self.access.authorize,
                                 self.ocr, download=download)
        self.tools = OrderTools(self.access, self.workflow)
        self.channel = OrderChannel(self.tools, self.messages, Screenshot(), download)
        self.tools.notify = self.channel.notify

    async def click(self, op, which=0, *, form=None, value=None, sender=USER, chat=CHAT, original=None):
        await self.channel.callback(sender_id=sender, chat_id=chat, message_id=original or f"om_card_{which}",
                                    event_id=eid(), value=value or self.messages.button(op, which), form=form or {})

    async def message(self, *, photo="", text="", chat_type="p2p"):
        await message_handler._handle_im_message_data(
            msg_type="image" if photo else "text", chat_type=chat_type, chat_id=CHAT, sender_id=USER,
            message_id="om_source_" + (photo or eid()), event_id=eid(),
            raw_content=json.dumps({"image_key": photo} if photo else {"text": text}))


@pytest.fixture
def case(store, monkeypatch):  # noqa: F811
    c = ChannelCase(store)
    monkeypatch.setattr(order_channel, "_channel", c.channel)
    c.replies = AsyncMock()
    monkeypatch.setattr(message_handler, "_reply_text", c.replies)
    with chat_scope("private"):
        yield c


def test_two_images_convert_original_only_once_and_no_assumed_volume(case):
    async def run():
        await case.message(photo="1")
        await case.message(photo="2")
        assert case.quoter.calls == 2 and case.ocr.inputs == []
        first, second = (case.messages.button("convert", i) for i in (0, 1))
        assert first["id"] != second["id"]
        caller = await case.access.console(SESSION)
        assert case.store.recent(caller) == []
        with pytest.raises(OrderError):
            await case.workflow.run(caller, {"action": "status", "id": first["id"]}, eid())
        await case.click("convert", 0)
        await case.click("convert", 0, value=first)
        assert case.ocr.inputs == [("qwen", b"1")]
        assert case.downloads[-1] == ("om_source_1", "1")
        record, = case.store.recent(caller)
        assert record["fields"]["weight_kg"] == "36" and record["fields"]["receiver_address"].endswith("1号")
        assert "volume_m3" not in record["fields"] and record["kind"] == "order"
        assert not record.get("origin") and not record["quote"]
        assert case.store.read(caller, second["id"])["kind"] == "inquiry"
        await case.click("quote", 0, form={"volume_m3": "0.1"})
        assert case.quoter.calls == 3
        await case.click("select")
        assert case.messages.button("confirm")["offer"]
        assert case.platform.count == 0
        with case.store.cursor() as cursor:
            cursor.execute("SELECT count(*) n FROM boyi_waybills")
            assert cursor.fetchone()["n"] == 0
    asyncio.run(run())


def test_missing_type_group_denial_doubts_private_form_and_stale_card(case):
    async def run():
        for kind in ("group", ""):
            await case.message(text="开单 收货人：虚构乙", chat_type=kind)
        assert len(case.replies.await_args_list) == 2 and not case.messages.cards
        assert "虚构乙" not in str(case.replies.await_args_list)
        await case.message(photo="3")
        assert case.quoter.calls == 0
        await case.click("quote", form={"weight_kg": "42", "volume_m3": "0.1"})
        await case.click("convert")
        key = case.messages.button("quote")["id"]
        caller = await case.access.console(SESSION)
        draft = case.store.read(caller, key)
        assert draft["fields"]["weight_kg"] == "42" and draft["fields"]["volume_m3"] == "0.1"
        await case.click("quote", form={"receipt_required": "否"})
        await case.click("select")
        old = case.messages.button("confirm")
        for bad in (dict(sender="ou_other"), dict(chat="oc_other"), dict(original="om_forwarded")):
            with pytest.raises(OrderError):
                await case.click("confirm", **bad)
        case.identity.current = replace(case.identity.current, active=False)
        with pytest.raises(OrderError):
            await case.click("confirm")
        case.identity.current = replace(case.identity.current, active=True)
        case.quoter.lines = ("按票加收提示变化",)
        await case.click("confirm")
        assert "按票加收提示变化" in str(case.messages.cards["om_card_0"])
        await case.click("confirm", value=old)
        assert case.platform.count == 0
        await case.click("select")
        await case.click("confirm")
        assert case.platform.count == 1
        assert case.store.read(caller, key)["phase"] == "issued"
    asyncio.run(run())


def test_pasted_wechat_private_and_signed_console_share_one_parser(case):
    async def run():
        text = "演练甲 13800000000 虚构市样本区演练路8号\n样品2件 10公斤 0.2方 送货上门"
        admin = await case.access.console(SESSION)
        parsed = await case.tools.console({"action": "parse_text", "text": text}, SESSION, eid(), 30)
        assert parsed["data"]["check_service"] and not case.store.recent(admin)
        await case.message(text="开单\n" + text)
        row, = case.store.recent(admin)
        assert row["fields"] == parsed["data"]["fields"]
        assert row["phase"] == "quoted" and not row["selected"] and case.quoter.calls == 1
        assert "送货上门" in str(case.messages.cards["om_card_0"])
        assert not case.platform.count
        await case.message(text="开单\n" + text + "\n到付 12元")
        await case.message(text="开单\n收件人：样例甲\n收件地址：虚构市样本区甲路8号\n重量：12公斤")
        assert case.quoter.calls == 1 and not case.platform.count
        assert all(not r["selected"] for r in case.store.recent(admin))
    asyncio.run(run())


def test_codex_record_opens_in_same_private_feishu_account_and_quotes_only_on_request(case):
    async def run():
        granted = replace(case.identity.current, agent={"business.query": "direct", "plugins.execute": "direct"})
        box = Inbox(case.store, "draft-test", 7, PERSON)
        ref = {"transfer_id": eid()}
        message = "演练甲 13800000000 虚构市样本区演练路8号\n样品2件 10公斤 0.2方"
        result = await box.execute(CREATE, {**ref, "message": message}, granted)
        assert result["status"] == "draft_verified" and not case.quoter.calls and not case.messages.cards
        await case.message(text="开单记录")
        assert "Codex" in str(case.messages.cards["om_card_0"])
        await case.click("open", 0)
        assert case.messages.button("quote", 1)["id"] == result["order_id"]
        assert "演练甲" in str(case.messages.cards["om_card_1"]) and not case.quoter.calls
        await case.click("quote", 1, form={**FIELDS, "receipt_required": "否"})
        assert case.quoter.calls == 1 and not case.platform.count
        assert (await box.execute(STATUS, ref, granted))["status"] == "handed_over"
        status = await case.tools.console({"action": "status", "id": result["order_id"]}, SESSION, eid(), 30)
        assert status["data"]["phase"] == "quoted" and status["data"]["from_codex"]
        assert status["data"]["fields"]["receiver_name"] == FIELDS["receiver_name"]
        assert not status["data"]["can_confirm"] and not status["data"]["selected"]
    asyncio.run(run())


@pytest.mark.parametrize("decodable", [True, False])
def test_owner_can_add_a_photo_without_losing_the_original_draft_reference(case, decodable):
    async def run():
        granted = replace(case.identity.current, agent={"business.query": "direct"})
        box = Inbox(case.store, "draft-test", 7, PERSON)
        ref = {"transfer_id": eid()}
        result = await box.execute(CREATE, {**ref, "message": "演练甲 13800000000 虚构市样本区甲路8号"}, granted)

        def decode(_data):
            if decodable:
                return b"test-image"
            raise OrderError("无法识别本次样张。")

        case.ocr.decode = decode
        response = await case.tools.console({"action": "recognize", "id": result["order_id"], "version": 1,
                                             "image": "AAAA"}, SESSION, eid(), 30)
        updated = response["data"]
        assert updated["recognition"]["status"] == ("done" if decodable else "failed")
        assert updated["from_codex"] and updated["fields"]["receiver_name"] == "演练甲"
        receipt = await box.execute(STATUS, ref, granted)
        assert receipt["status"] == "handed_over" and receipt["order_id"] == result["order_id"]
        assert "演练甲" not in str(receipt) and not case.quoter.calls and not case.platform.count
    asyncio.run(run())


def test_native_text_entry_reopen_console_and_confirm_requires_separate_click(case):
    async def run():
        await case.message(text="开单\n收件人：样例甲\n品名：纸盒\n重量：12公斤\n体积：0.2方")
        first = case.messages.button("quote")
        assert "样例甲" in str(case.messages.cards["om_card_0"])
        await case.click("quote", form={**FIELDS, "receipt_required": "否"})
        await case.click("select")
        old_confirm = case.messages.button("confirm")
        await case.message(text="确认开单")
        assert not case.platform.count
        assert case.replies.await_args.args[1].startswith("请在本人原卡片")
        await case.message(text="开单记录")
        await case.click("open", 1)
        with pytest.raises(OrderError):
            await case.click("confirm", 1, value=old_confirm)
        assert first["id"] == case.messages.button("confirm", 2)["id"]
        case.quoter.price = "0"
        changed = await case.tools.console({"action": "confirm", "id": first["id"],
                                           "version": old_confirm["version"], "offer": old_confirm["offer"]},
                                          SESSION, eid(), 120)
        assert changed["ok"] and changed["data"]["changed"]
        assert "已重新查询三家" in str(case.messages.cards["om_card_2"])
        model = case.messages.button("select", 2)
        await case.click("confirm", value=old_confirm)
        assert case.platform.count == 0 and "¥0" in str(case.messages.cards["om_card_0"])
        result = await case.tools.console({"action": "select", "id": model["id"], "offer": model["offer"],
                                           "version": model["version"]}, SESSION, eid(), 120)
        assert result["ok"] and result["data"]["can_confirm"]
        case.platform.final = "0"
        await case.click("confirm", 2)
        assert case.platform.count == 1
        result = await case.tools.console({"action": "status", "id": model["id"]}, SESSION, eid(), 120)
        assert result["data"]["receipt"]["number"] == case.platform.number
        assert result["data"]["receipt"]["system_price"] == "0"
    asyncio.run(run())


def test_recognition_race_uses_snapshot_and_does_not_overwrite_new_edit(case):
    async def run():
        import threading
        await case.message(photo="1")
        card = case.messages.button("convert")
        can_start, can_finish = threading.Event(), threading.Event()
        read = case.ocr.recognize

        def delayed(name, image):
            can_start.set()
            if not can_finish.wait(4):
                raise TimeoutError
            return read(name, image)

        case.ocr.recognize = delayed
        task = asyncio.create_task(case.click("convert"))
        try:
            assert await asyncio.to_thread(can_start.wait, 4)
            user = await case.access.console(SESSION)
            version = case.store.read(user, card["id"])["version"]
            case.store.set_engine(replace(user, super_admin=True), "paddle")
            await case.workflow.run(user, {"action": "save", "id": card["id"], "version": version,
                                           "fields": {"receiver_name": "手填姓名"}}, eid())
        finally:
            can_finish.set()
            await task
        saved = case.store.read(user, card["id"])
        assert saved["fields"] == {"receiver_name": "手填姓名"}
        assert case.ocr.inputs == [("qwen", b"1")] and saved["recognition"]["status"] == "superseded"
        await case.message(photo="2")
        await case.click("convert", 1)
        assert case.ocr.inputs[-1] == ("paddle", b"2")
    asyncio.run(run())


def test_untrusted_principals_no_extra_fields_or_implicit_booking(case):
    async def run():
        caller = await case.access.private(USER, CHAT, source={"message_id": "om_0"})
        for principal in ({**SESSION, "actor_type": "mcp"}, {**SESSION, "channel": "agent"},
                          {**SESSION, "authenticated_by": "local"},
                          {**SESSION, "authenticated_by": "feishu_admin_binding"}):
            denied = await case.tools.console({"action": "start", "fields": {}}, principal, eid(), 120)
            assert not denied["ok"]
        for args in ({"action": "start", "fields": {}, "manual_id": 8},
                     {"action": "start", "fields": {"freight_fee": "1"}},
                     {"action": "switch", "engine": "paddle"},
                     {"action": "start", "fields": {}, "confirmed": True}):
            with pytest.raises(OrderError):
                await case.tools.private(caller, args, eid())
        assert not case.store.recent(caller)
        assert not (await case.tools.console({"action": "switch", "engine": "paddle"}, SESSION, eid(), 30))["ok"]
        case.identity.current = replace(case.identity.current, agent={"plugins.execute": "review"})
        actor = await case.access.private(USER, CHAT, message_id="om_x")
        with pytest.raises(OrderError):
            await case.access.authorize(actor, "confirm")
    asyncio.run(run())


def test_convert_directly_from_trial_form_keeps_the_edits_and_source(case):
    async def run():
        await case.message(photo="3")
        card = case.messages.cards["om_card_0"]
        form, = [v for v in card["body"]["elements"] if v["tag"] == "form"]
        convert, = [b for b in form["elements"] if b.get("name") == "send_convert"]
        assert convert["form_action_type"] == "submit"
        edited = {"weight_kg": "72", "volume_m3": "0.4", "receiver_address": "已核对示例街三号"}
        await case.click("convert", form=edited)
        caller = await case.access.console(SESSION)
        order, = case.store.recent(caller)
        assert edited.items() <= order["fields"].items()
        assert set(order["recognition"]["suggested"]).isdisjoint(edited)
        assert case.ocr.inputs == [("qwen", b"3")] and not case.quoter.calls
        assert not case.platform.count
        await case.click("quote", form={"receiver_name": "本人核对"})
        saved = case.store.read(caller, order["id"])
        assert saved["fields"]["receiver_name"] == "本人核对"
        assert "receiver_name" not in saved["recognition"]["suggested"]
        assert "sender_phone" in saved["recognition"]["suggested"]
    asyncio.run(run())



def test_long_fields_are_readable_without_truncation_or_an_invalid_input(case):
    async def run():
        oversized = "整箱" * 999 + "末尾"
        fields = {**FIELDS, "remark": oversized}
        started = await case.tools.console({"action": "start", "fields": fields}, SESSION, eid(), 120)
        assert started["ok"]
        await case.message(text="开单记录")
        await case.click("open", 0)
        key = "om_card_1"
        view = case.messages.cards[key]
        body = view["body"]["elements"]
        assert all(element["tag"] != "form" for element in body)
        assert "超过卡片输入长度" in str(view)
        assert oversized in "".join(e["text"]["content"] for e in body if e["tag"] == "div")
        reprice = case.messages.button("reprice", 1)
        await case.click("quote", 1, value={**reprice, "order_action": "quote"}, form={"remark": "截短"})
        assert case.quoter.calls == 0 and "末尾" in str(case.messages.cards[key])
        await case.click("reprice", 1)
        assert case.quoter.calls == 1
        assert "末尾" in str(case.messages.cards[key])
        assert not case.platform.count
    asyncio.run(run())


def test_large_notices_remain_complete_across_original_message_pages(case):
    async def run():
        await case.message(text="开单")
        notices = tuple(f"区域{i}（原文）" + "限时送货须核对" * 108 for i in range(18))
        case.quoter.lines = notices
        await case.click("quote", form=FIELDS)
        pages = []
        for index in range(10):
            card = case.messages.cards["om_card_0"]
            assert len(json.dumps(card, ensure_ascii=False, separators=(",", ":")).encode()) <= 27_000
            body = card["body"]["elements"]
            assert body[0]["text"]["content"].startswith(f"第 {index + 1} / ")
            pages.append("".join(e["text"]["content"] for e in body[1:] if e["tag"] == "div"))
            actions = [b for b in buttons(card) if b["order_action"] == "page" and b["page"] == index + 1]
            if not actions:
                break
            await case.click("page", value=actions[0])
        assert len(pages) > 1
        assert all(sum(notice in page for page in pages) == 1 for notice in notices)
        assert "\n".join(notices) in "".join(pages)
        assert not case.platform.count
    asyncio.run(run())



@pytest.mark.parametrize("origin", ["message", "image", "remark"])
def test_payment_cue_allows_readonly_comparison_but_never_an_ordinary_submit(case, origin):
    async def run():
        if origin == "image":
            recognize = case.ocr.recognize
            case.ocr.recognize = lambda name, image: replace(recognize(name, image), payment_review=True)
            await case.message(photo="1")
            await case.click("convert")
        else:
            await case.message(text="开单\n请代收货款" if origin == "message" else "开单")
        key = case.messages.button("quote")["id"]
        fields = {**FIELDS, "remark": "请垫付运费"} if origin == "remark" else FIELDS
        await case.click("quote", form=fields)
        assert "代收" in str(case.messages.cards["om_card_0"])
        await case.click("select")
        assert not any(v["order_action"] == "confirm" for v in buttons(case.messages.cards["om_card_0"]))
        caller = await case.access.console(SESSION)
        state = case.store.read(caller, key)
        assert state["phase"] == "selected" and state["quote"]["providers"][1]["offers"]
        with pytest.raises(OrderError, match="人工核对"):
            await case.workflow.run(caller, {"action": "confirm", "id": key,
                                             "version": state["version"], "offer": state["selected"]}, eid())
        refreshed = await case.workflow.run(caller, {"action": "quote", "fields": fields, "id": key,
                                                     "version": state["version"], "financial_review": False}, eid())
        assert refreshed["review_reason"] and not case.platform.count
    asyncio.run(run())
