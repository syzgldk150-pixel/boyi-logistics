"""Short MySQL transactions. Nothing in this table is a replayable work queue."""
from __future__ import annotations

import json
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from pymysql.err import IntegrityError

from agent.waybill_order.contract import OrderError
from shared.automation_project_authorization import canonical_sha256 as digest
from shared.logistics_tables import waybill_table
from shared.waybill_writer import WaybillWriter
from shared.waybill_links import (
    MANUAL_WAYBILL_EDIT_FIELDS, manual_waybill_fingerprint, normalize_waybill_status,
    split_manual_weight_volume, stored_waybill_text, waybill_link_text,
)

MANUAL = waybill_table("manual")
CHANGED = "这票资料已更新，请查看最新状态后再操作。"


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _decode(row):
    if not row:
        raise OrderError("未找到本人这票记录，请从原入口重新打开。")
    state = row["state_json"]
    if not isinstance(state, dict):
        state = json.loads(state)
    if (row["order_id"], row["revision"], row["phase"]) != (state["id"], state["version"], state["phase"]):
        raise OrderError("出单状态无法核实，请暂停操作。")
    return state


def _event(cur, caller, state, step, request_id):
    cur.execute("""INSERT INTO waybill_order_events
        (order_id,revision,channel,actor_hash,request_hash,action,phase,observed_utc)
        VALUES(%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))""", (
        state["id"], state["version"], caller.channel, digest([caller.person_id, caller.actor.actor_id]),
        digest([caller.channel, request_id]), step, state["phase"]))


class ManualConflict(OrderError):
    """The locked original changed before crossing the external submission boundary."""


def _manual(cur, manual_id, *, unlinked=True):
    cur.execute(f"""SELECT id,waybill_no,status,linked_platform,linked_waybill_no,updated_at,
        {",".join(MANUAL_WAYBILL_EDIT_FIELDS)}
        FROM {MANUAL} WHERE id=%s AND source='manual' FOR UPDATE""", (manual_id,))
    row = cur.fetchone()
    if not row or normalize_waybill_status(row["status"]) == "cancelled":
        raise ManualConflict("原博益单不存在或已作废。")
    if unlinked and (row["linked_platform"] or row["linked_waybill_no"]):
        raise ManualConflict("原博益单已经绑定平台单号，请核对已有记录。")
    return row


def _manual_matches(row, fields):
    measures = split_manual_weight_volume(row["weight_volume"])
    if not measures:
        return False
    keys = ("sender_name", "sender_phone", "sender_address", "receiver_name", "receiver_phone",
            "receiver_address", "goods_name_lines", "package_type_lines", "quantity_lines",
            "delivery_method", "payment_method", "destination_site", "remark")
    receipt = stored_waybill_text(row["receipt_required"]).strip()
    return (all(stored_waybill_text(row[k]).replace("\r\n", "\n").strip() == fields.get(k, "") for k in keys)
            and receipt in {"", "0", "1"} and (receipt == "1") == fields.get("receipt_required", False)
            and measures == (fields.get("weight_kg", ""), fields.get("volume_m3", "")))


def _manual_version(row):
    # The legacy edit timestamp has second precision. Same-second changes still invalidate approval.
    return digest([row["waybill_no"], str(row["updated_at"]), manual_waybill_fingerprint(row)])


def _bind_original(row, state):
    if not _manual_matches(row, state["fields"]):
        raise ManualConflict("开单资料与原博益手工单不一致，请核对原单。")
    state["manual_version"] = _manual_version(row)
    state["manual_number"] = row["waybill_no"]
    state["manual_review"] = any(stored_waybill_text(row[k]).strip() not in {"", "0", "0.00", "0.0"}
                                 for k in ("insurance_amount", "cod_amount"))


def order_key(caller, request_id):
    source = [caller.person_id, caller.channel, request_id]
    return str(uuid5(NAMESPACE_URL, "waybill-order/" + digest(source)))


class Orders:
    def __init__(self, cursor_scope):
        self.cursor = cursor_scope

    def find(self, caller, key):
        with self.cursor() as cur:
            cur.execute("SELECT * FROM waybill_order_sessions WHERE person_id=%s AND order_id=%s",
                        (caller.person_id, key))
            row = cur.fetchone()
            return _decode(row) if row is not None else None

    def read(self, caller, key):
        state = self.find(caller, key)
        if state is None:
            raise OrderError("未找到本人这票记录，请从原入口重新打开。")
        return state

    def recent(self, caller):
        with self.cursor() as cur:
            cur.execute("""SELECT * FROM waybill_order_sessions WHERE person_id=%s AND JSON_UNQUOTE(JSON_EXTRACT(state_json,'$.kind'))='order'
                ORDER BY updated_utc DESC,order_id LIMIT 20""", (caller.person_id,))
            rows = [_decode(r) for r in cur.fetchall()]
            if caller.channel == "feishu":
                binding = digest([caller.actor.actor_id, caller.chat_id])
                return [r for r in rows if not r.get("binding") or r["binding"] == binding]
            return rows

    def create(self, caller, state, request_id):
        source = [caller.person_id, caller.channel, request_id]
        order_id = order_key(caller, request_id)
        identity = digest([source, state.get("manual_id"), state.get("origin"), state.get("fields"),
                           state.get("financial_review")])
        state = {**state, "id": order_id, "version": 1}
        manual = state.get("manual_id")
        try:
            with self.cursor() as cur:
                if manual:
                    row = _manual(cur, manual, unlinked=False)
                    cur.execute("SELECT * FROM waybill_order_sessions WHERE manual_id=%s AND person_id=%s FOR UPDATE",
                                (manual, caller.person_id))
                    existing = cur.fetchone()
                    if existing:
                        saved = _decode(existing)
                        receipt = saved.get("receipt") or {}
                        if saved["phase"] == "issued" and (row["linked_platform"], row["linked_waybill_no"]) != (
                            receipt.get("platform"), receipt.get("number"),
                        ):
                            raise ManualConflict("已有平台出单记录，原关联已变化，请先核对。")
                        return saved
                    if row["linked_platform"] or row["linked_waybill_no"]:
                        raise ManualConflict("原博益单已经绑定平台单号，请核对已有记录。")
                    _bind_original(row, state)
                cur.execute("""INSERT INTO waybill_order_sessions
                    (order_id,person_id,revision,phase,state_json,creation_hash,manual_id,updated_utc)
                    VALUES(%s,%s,1,%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
                    (order_id, caller.person_id, state["phase"], _json(state), identity, manual))
                _event(cur, caller, state, "create", request_id)
        except IntegrityError:
            with self.cursor() as cur:
                cur.execute("""SELECT * FROM waybill_order_sessions WHERE order_id=%s AND person_id=%s
                    AND creation_hash=%s""", (order_id, caller.person_id, identity))
                row = cur.fetchone()
                if not row:
                    raise OrderError("请求资料已变化或这张博益单已有开单记录，请先核对。") from None
                return _decode(row)
        return state

    def commit(self, caller, state, action, request_id, *, manual=None):
        candidate = {**state, "version": state["version"] + 1}
        result = candidate.get("receipt") or {}
        try:
            with self.cursor() as cur:
                if manual is not None:
                    if (caller.channel != "console" or action != "save_boyi" or candidate.get("manual_id")
                            or set(manual) != set(MANUAL_WAYBILL_EDIT_FIELDS)):
                        raise ManualConflict("本票已保存或保存资料不完整，未重复建单。")
                    cur.execute("""SELECT revision,manual_id FROM waybill_order_sessions
                        WHERE order_id=%s AND person_id=%s FOR UPDATE""", (candidate["id"], caller.person_id))
                    locked = cur.fetchone()
                    if not locked or locked["manual_id"] or locked["revision"] != state["version"]:
                        raise OrderError(CHANGED)
                    key, number = WaybillWriter().create_manual_in_transaction(
                        cur, manual, "", datetime.now().isoformat(timespec="seconds"))
                    original = _manual(cur, key)
                    if not number or original["waybill_no"] != number:
                        raise ManualConflict("博益单号未核实，未向平台提交。")
                    candidate["manual_id"] = key
                    _bind_original(original, candidate)
                    if candidate["phase"] == "checking" and candidate["manual_review"]:
                        raise ManualConflict("博益单含代收或保价，未向平台提交。")
                if action == "submit" and not candidate.get("manual_id"):
                    raise ManualConflict("尚未保存博益单，未向平台提交。")
                if action in {"save", "quote", "submit", "estimate"} and candidate.get("manual_id"):
                    original = _manual(cur, candidate["manual_id"])
                    if action in {"save", "quote"} and caller.channel == "console":
                        # Only a new explicit save / price request from the original Console form
                        # can accept the latest version. Never refresh a prior confirmation.
                        _bind_original(original, candidate)
                    elif (_manual_version(original) != candidate["manual_version"]
                          or not _manual_matches(original, candidate["fields"])):
                        raise ManualConflict("原博益单资料已修改，请从后台原单重新询价。本次未提交。")
                cur.execute("""UPDATE waybill_order_sessions
                    SET revision=%s,phase=%s,state_json=%s,manual_id=%s,platform=%s,platform_account=%s,platform_number=%s,
                        updated_utc=UTC_TIMESTAMP(6)
                    WHERE order_id=%s AND person_id=%s AND revision=%s""",
                    (candidate["version"], candidate["phase"], _json(candidate), candidate.get("manual_id"), result.get("platform"),
                     result.get("account"), result.get("number"), candidate["id"], caller.person_id, state["version"]))
                if cur.rowcount != 1:
                    raise OrderError(CHANGED)
                _event(cur, caller, candidate, action, request_id)
        except IntegrityError:
            raise OrderError("请求已处理或平台单号已登记，请核对原单。") from None
        return candidate

    def link(self, caller, state):
        """Only after recording the verified platform receipt. Never creates a BY row."""
        receipt, key = state["receipt"], state["manual_id"]
        platform, number = receipt["platform"], receipt["number"]
        with self.cursor() as cur:
            row = _manual(cur, key, unlinked=False)
            before = (row["linked_platform"], row["linked_waybill_no"])
            if before == (platform, number):
                return
            if (any(before) or _manual_version(row) != state["manual_version"]
                    or not _manual_matches(row, state["fields"])):
                raise OrderError("平台已出单，原博益单关联或资料已变化，请核对。")
            cur.execute(f"""SELECT id FROM {MANUAL} WHERE linked_platform=%s AND linked_waybill_no=%s
                AND id<>%s FOR UPDATE""", (platform, number, key))
            if cur.fetchone():
                raise OrderError("平台单号已关联其他博益单，请核对。")
            cur.execute(f"""UPDATE {MANUAL} SET linked_platform=%s,linked_waybill_no=%s,updated_at=%s
                WHERE id=%s AND source='manual'""", (platform, number, state["confirmed_at"], key))
            if cur.rowcount != 1:
                raise OrderError("原单关联未完成。")
            change = [{"field": "linked_waybill", "label": "绑定平台运单",
                       "before": "", "after": waybill_link_text(platform, number)}]
            cur.execute("""INSERT INTO boyi_waybill_edit_logs
                (waybill_id,waybill_no,request_id,request_sha256,actor_id,actor_name,changes_json)
                VALUES(%s,%s,%s,%s,%s,%s,%s)""", (key, row["waybill_no"], state["attempt"],
                digest([key, platform, number]), caller.actor.actor_id, caller.actor.display_name, _json(change)))

    def bind_card(self, caller, order_id, message_id, purpose="order"):
        self.read(caller, order_id)
        if not message_id or caller.channel != "feishu" or not caller.chat_id or purpose not in {"order", "index"}:
            raise OrderError("原私聊卡片缺少身份。")
        delivery = _json([caller.actor.actor_id, caller.chat_id, message_id]) if purpose == "order" else None
        with self.cursor() as cur:
            cur.execute("""INSERT INTO waybill_order_cards
                (message_hash,bindings_hash,order_id,created_utc,purpose,delivery_json)
                VALUES(%s,%s,%s,UTC_TIMESTAMP(6),%s,%s)
                ON DUPLICATE KEY UPDATE message_hash=message_hash""",
                (digest(message_id), digest([caller.person_id, caller.actor.actor_id, caller.chat_id]),
                 order_id, purpose, delivery))

    def card_target(self, caller, order_id):
        with self.cursor() as cur:
            cur.execute("""SELECT c.delivery_json FROM waybill_order_cards c
                JOIN waybill_order_sessions s ON s.order_id=c.order_id
                WHERE s.person_id=%s AND c.order_id=%s AND c.purpose='order' AND c.delivery_json IS NOT NULL
                ORDER BY c.created_utc DESC LIMIT 1""", (caller.person_id, order_id))
            row = cur.fetchone()
            if row:
                value = row["delivery_json"]
                return json.loads(value) if isinstance(value, str) else value
            return None

    def check_card(self, caller, order_id, purpose="order"):
        with self.cursor() as cur:
            cur.execute("""SELECT order_id FROM waybill_order_cards
                WHERE message_hash=%s AND bindings_hash=%s AND order_id=%s AND purpose=%s""",
                (digest(caller.message_id), digest([caller.person_id, caller.actor.actor_id, caller.chat_id]),
                 order_id, purpose))
            if not cur.fetchone():
                raise OrderError("请在原机器人私聊中打开本人最新的开单卡片。")

    def engine(self):
        with self.cursor() as cur:
            cur.execute("SELECT setting_value FROM waybill_order_settings WHERE setting_name='ocr'")
            row = cur.fetchone()
            return row["setting_value"] if row else "qwen"

    def set_engine(self, caller, name):
        if not caller.super_admin or caller.channel != "console" or name not in {"qwen", "paddle"}:
            raise OrderError("仅后台超级管理员可管理开单识别引擎。")
        with self.cursor() as cur:
            cur.execute("""INSERT INTO waybill_order_settings
                (setting_name,setting_value,updated_by,updated_utc) VALUES('ocr',%s,%s,UTC_TIMESTAMP(6))
                ON DUPLICATE KEY UPDATE setting_value=%s,updated_by=%s,updated_utc=UTC_TIMESTAMP(6)""",
                (name, caller.person_id, name, caller.person_id))
