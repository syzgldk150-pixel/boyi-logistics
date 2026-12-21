"""派件账单的存储（迁移 093–095）：派送费规则版本、每单确认、单行设置。

账单行本身由 Agent 用每日到货表与融辉结算明细即时组成（``shared.finance.delivery_bills``），
这里只保存人做过的事。每次写入都在 ``FinanceRepository._write`` 的一个事务里，按请求标识幂等；
确认时锁住该单的记录、核对版本，并在库里重新选一次派送费规则，与查询时看到的不一致就拒绝。
2026-11-26 起增值费取融辉结算明细（Agent 组账单时算好，确认时随行记下），不再人工保存；不算派送费的
配送方式（开单自提）确认时派送费与规则都为空。迁移 093 的增值费人工选择列与明细表保留旧数据，不再写入。
确认记录保留金额、规则版本与计算过程。迁移 130 在账单和结算明细保存计费日期来源，沿用 arrival_date 存计费日。
2026-12-01（迁移 097，131 扩展司机类型与业务范围）：账单里的单可分给司机（没确认的也行），每个司机可单独设派送费规则，
没设用默认；司机结算单只算已确认的单（金额取确认时记下的应付），生成后这些单锁定，作废结算单才解锁；不进总账。
2026-12-03（迁移 098）：每单可人工录入“其他增值费”（≥0，大于 0 须写原因，默认 0），算进应付；只能在确认前改，
撤销确认不清掉它；结算单另记其他增值费合计与每单金额、原因。
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from decimal import Decimal
from typing import Any, Mapping, Sequence

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.delivery_adjustments import DeliveryAdjustmentsMixin, driver_to_pay
from shared.finance.delivery_bills import (
    MAX_BATCH,
    parse_driver_id,
    parse_driver_name,
    parse_extra_fee,
    parse_rule_form,
    parse_settings,
    parse_value_added,
    ronghui_fee_fields,
    segments_text,
)
from shared.finance.delivery_drafts import (
    DeliveryDraftsMixin, check_claimed_fees, draft_list, draft_number, draft_owners, lock_draft, occupied,
    return_to_draft, settlement_items,
)
from shared.finance.delivery_reprice import DeliveryRepriceMixin
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import FinanceActor, expected_revision, parse_request_id
from shared.finance.money import quantize_storage

_ITEM_COLUMNS = (
    "tracking_number, arrival_date, date_source, status, billing_date, fee_kinds_json, values_json, manual_json, fee_result_json,"
    " value_added_total, extra_fee, extra_fee_reason, extra_fee_by, extra_fee_at, fees_updated_by, fees_updated_at, ronghui_amount, settlement_weight, pieces, delivery_fee,"
    " delivery_rule_id, delivery_steps_json, payable_total, confirmed_by, confirmed_at, revision,"
    " driver_id, assigned_by, assigned_at, settlement_id, entry_source, driver_to_pay, driver_edited"
)
_RULE_COLUMNS = (
    "id, driver_id, effective_from, segments_json, rounding, content_json, value_added_json, status, note, created_by,"
    " created_at, retired_by, retired_at, revision"
)


def _load(value: Any) -> Any:
    if value is None:
        return None
    return json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value


def _iso(value: Any) -> str | None:
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat(sep=" ", timespec="seconds") if isinstance(value, dt.datetime) else value.isoformat()
    return None if value is None else str(value)


def _amount(value: Any) -> str | None:
    return None if value is None else format(quantize_storage(value), "f")


def _profile(payload):
    values = {"driver_type": ("fixed", "temporary"), "service_role": ("both", "delivery", "pickup")}
    if any(key in payload and payload[key] not in allowed for key, allowed in values.items()):
        raise FinanceValidationError("请选择有效的司机类型和业务范围。")
    return {key: payload[key] for key in values if key in payload}


def _derived(base: str, label: str) -> str:
    return str(uuid.uuid5(uuid.UUID(base), label))


def _rule_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {"id": int(row["id"]), "driver_id": None if row.get("driver_id") is None else int(row["driver_id"]),
            "effective_from": _iso(row["effective_from"]), "segments": _load(row["segments_json"]),
            "rounding": row["rounding"], "content": _load(row["content_json"]),
            "value_added": _load(row.get("value_added_json")), "status": row["status"],
            "note": row.get("note"), "created_by": row["created_by"], "created_at": _iso(row["created_at"]),
            "retired_by": row.get("retired_by"), "retired_at": _iso(row.get("retired_at")), "revision": int(row["revision"])}


class DeliveryBillsMixin(DeliveryAdjustmentsMixin, DeliveryDraftsMixin, DeliveryRepriceMixin):
    """派件账单的读写；``self._read`` / ``self._write`` 来自 ``FinanceRepository``。"""

    # -- 读 --------------------------------------------------------------------------------

    def delivery_settings(self) -> dict[str, Any]:
        def read(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT include_types_json, exclude_types_json, value_added_types_json,"
                           " no_fee_methods_json, revision, updated_by, updated_at"
                           " FROM finance_delivery_bill_settings WHERE id=1")
            row = fetchone(cursor)
            if row is None:
                raise FinanceError("DELIVERY_SETTINGS_MISSING", "派件账单设置缺失，请检查迁移 093 是否已执行。", http_status=503)
            return {"include_types": _load(row["include_types_json"]) or [],
                    "exclude_types": _load(row["exclude_types_json"]) or [],
                    "value_added_types": _load(row["value_added_types_json"]) or [],
                    "no_fee_methods": _load(row["no_fee_methods_json"]) or [], "revision": int(row["revision"]),
                    "updated_by": row["updated_by"], "updated_at": _iso(row["updated_at"])}

        return self._read(read)

    def delivery_rules(self) -> list[dict[str, Any]]:
        def read(cursor: Any) -> list[dict[str, Any]]:
            cursor.execute(f"SELECT {_RULE_COLUMNS} FROM finance_delivery_fee_rules ORDER BY effective_from DESC, id DESC")
            rules = [_rule_view(row) for row in fetchall(cursor)]
            cursor.execute("SELECT delivery_rule_id, COUNT(*) AS used FROM finance_delivery_bill_items"
                           " WHERE status='confirmed' GROUP BY delivery_rule_id")
            used = {int(row["delivery_rule_id"]): int(row["used"]) for row in fetchall(cursor) if row["delivery_rule_id"]}
            for rule in rules:
                rule["confirmed_count"] = used.get(rule["id"], 0)
            return rules

        return self._read(read)

    def delivery_items(self, tracking_numbers: Sequence[str], *, include_settlement_details: bool = False) -> dict[str, dict[str, Any]]:
        codes = sorted({str(code) for code in tracking_numbers})
        if not codes:
            return {}

        def read(cursor: Any) -> dict[str, dict[str, Any]]:
            items: dict[str, dict[str, Any]] = {}
            columns = _ITEM_COLUMNS + (", ronghui_detail_json" if include_settlement_details else "")
            for index in range(0, len(codes), 500):
                chunk = codes[index:index + 500]
                marks = ",".join(["%s"] * len(chunk))
                cursor.execute(f"SELECT {columns} FROM finance_delivery_bill_items WHERE tracking_number IN ({marks})",
                               tuple(chunk))
                for row in fetchall(cursor):
                    item = self._item_view(row)
                    if include_settlement_details:
                        item["ronghui_types"] = _load(row["ronghui_detail_json"])
                    items[row["tracking_number"]] = item
                for code, owner in draft_owners(cursor, chunk).items():
                    if code in items:
                        items[code].update(draft_id=owner["id"], draft_name=owner["name"])
                cursor.execute("SELECT tracking_number, position, fee_kind, fee_name, rule_id, version_label, outcome,"
                               " system_amount, amount, counted, note FROM finance_delivery_bill_fee_lines"
                               f" WHERE tracking_number IN ({marks}) ORDER BY tracking_number, position", tuple(chunk))
                for row in fetchall(cursor):
                    item = items.get(row["tracking_number"])
                    if item is not None:
                        item["lines"].append({
                            "position": int(row["position"]), "fee_kind": row["fee_kind"], "fee_name": row["fee_name"],
                            "rule_id": row.get("rule_id"), "version": row["version_label"], "outcome": row["outcome"],
                            "system_amount": _amount(row["system_amount"]), "amount": _amount(row["amount"]),
                            "counted": bool(row["counted"]), "note": row["note"]})
            return items

        return self._read(read)

    @staticmethod
    def _item_view(row: Mapping[str, Any]) -> dict[str, Any]:
        return {"tracking_number": row["tracking_number"], "arrival_date": _iso(row["arrival_date"]), "status": row["status"],
                "date_source": row["date_source"], "entry_source": row["entry_source"], "driver_to_pay": _amount(row.get("driver_to_pay")),
                "driver_edited": bool(row["driver_edited"]),
                "billing_date": _iso(row["billing_date"]), "fee_kinds": _load(row["fee_kinds_json"]) or [],
                "values": _load(row["values_json"]) or {}, "manual": _load(row["manual_json"]) or {},
                "fee_result": _load(row["fee_result_json"]), "value_added_total": _amount(row["value_added_total"]),
                "extra_fee": _amount(row.get("extra_fee")) or "0.0000", "extra_fee_reason": row.get("extra_fee_reason") or "",
                "extra_fee_by": row.get("extra_fee_by"), "extra_fee_at": _iso(row.get("extra_fee_at")),
                "fees_updated_by": row.get("fees_updated_by"), "fees_updated_at": _iso(row.get("fees_updated_at")),
                "ronghui_amount": _amount(row["ronghui_amount"]), "settlement_weight": _amount(row["settlement_weight"]),
                "pieces": row["pieces"], "delivery_fee": _amount(row["delivery_fee"]),
                "delivery_rule_id": None if row["delivery_rule_id"] is None else int(row["delivery_rule_id"]),
                "delivery_steps": _load(row["delivery_steps_json"]) or [], "payable_total": _amount(row["payable_total"]),
                "confirmed_by": row.get("confirmed_by"), "confirmed_at": _iso(row.get("confirmed_at")),
                "revision": int(row["revision"]), "lines": [],
                "driver_id": None if row.get("driver_id") is None else int(row["driver_id"]),
                "assigned_by": row.get("assigned_by"), "assigned_at": _iso(row.get("assigned_at")),
                "settlement_id": None if row.get("settlement_id") is None else int(row["settlement_id"])}

    # -- 设置与派送费规则 --------------------------------------------------------------------

    def save_delivery_settings(self, payload: Mapping[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise FinanceValidationError("设置内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        settings = parse_settings({key: value for key, value in payload.items() if key != "expected_revision"})

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT revision FROM finance_delivery_bill_settings WHERE id=1 FOR UPDATE")
            row = fetchone(cursor)
            if row is None:
                raise FinanceError("DELIVERY_SETTINGS_MISSING", "派件账单设置缺失，请检查迁移 093 是否已执行。", http_status=503)
            if int(row["revision"]) != revision:
                raise FinanceError("DELIVERY_SETTINGS_CHANGED", "设置已被别人修改，请刷新后重试。")
            cursor.execute("UPDATE finance_delivery_bill_settings SET include_types_json=%s,"
                           " exclude_types_json=%s, value_added_types_json=%s, no_fee_methods_json=%s,"
                           " revision=revision+1, updated_by=%s WHERE id=1",
                           (json_text(settings["include_types"]),
                            json_text(settings["exclude_types"]), json_text(settings["value_added_types"]),
                            json_text(settings["no_fee_methods"]), actor.label))
            return {**settings, "revision": revision + 1}

        return self._write(request_id=request_id, action="delivery_settings_save", target_type="delivery_bill_settings",
                           target_id=1, payload=dict(payload), actor=actor, work=work)

    def create_delivery_rule(self, form: Mapping[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """新增一版派送费规则；``form`` 里的 ``driver_id`` 给了就是这位司机单独的规则（2026-12-01），否则是默认规则。"""
        if not isinstance(form, Mapping):
            raise FinanceValidationError("派送费规则内容无效。")
        driver_id = parse_driver_id(form.get("driver_id"), allow_none=True)
        value_added = parse_value_added(form.get("value_added"))
        replacing = "replace_id" in form or "expected_revision" in form
        if replacing:
            old_id = form.get("replace_id")
            if type(old_id) is not int or not 0 < old_id < 10**18:
                raise FinanceValidationError("请先选择要替换的规则。")
            old_revision = expected_revision(form.get("expected_revision"))
        rule = parse_rule_form({k: v for k, v in form.items()
                                if k not in {"driver_id", "value_added", "replace_id", "expected_revision"}})

        def work(cursor: Any) -> dict[str, Any]:
            if driver_id is not None:
                self._driver_row(cursor, driver_id, active=True)
            cursor.execute("SELECT id,revision FROM finance_delivery_fee_rules WHERE status='active' AND effective_from=%s"
                           " AND driver_scope=%s FOR UPDATE", (rule["effective_from"], driver_id or 0))
            current = fetchone(cursor)
            if replacing:
                if not current or current["id"] != old_id or current["revision"] != old_revision:
                    raise FinanceError("DELIVERY_RULE_CHANGED", "同日规则已变化，请重新打开后核对。")
                # 保留旧版及历史引用。新版本插入失败时旧版同时回滚。
                cursor.execute("UPDATE finance_delivery_fee_rules SET status='retired',retired_by=%s,"
                               " retired_at=NOW(6),revision=revision+1 WHERE id=%s", (actor.label, old_id))
            elif current:
                raise FinanceError("DELIVERY_RULE_DATE_TAKEN", "这个执行日期已有在用的派送费规则，请重新打开后确认替换。")
            cursor.execute("INSERT INTO finance_delivery_fee_rules (driver_id, effective_from, segments_json, rounding,"
                           " content_json, value_added_json, note, created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                           (driver_id, rule["effective_from"], json_text(segments_text(rule["segments"])), rule["rounding"],
                            json_text(rule["content"]), None if value_added is None else json_text(value_added),
                            rule["note"], actor.label))
            rule_id = int(cursor.lastrowid)
            return {"id": rule_id, "driver_id": driver_id, "effective_from": rule["effective_from"].isoformat(),
                    **({"replaced_id": old_id} if replacing else {})}

        return self._write(request_id=request_id, action="delivery_rule_create", target_type="delivery_fee_rule",
                           target_id=f"{driver_id or 0}:{rule['effective_from'].isoformat()}", payload=dict(form),
                           actor=actor, work=work)

    def update_delivery_rule_value_added(self, rule_id: int, payload: Mapping[str, Any], *, request_id: Any,
                                         actor: FinanceActor) -> dict[str, Any]:
        """改一版在用规则勾选的增值费（2026-12-04）：只影响还没确认的单，已确认的单金额照旧。"""
        if not isinstance(payload, Mapping) or set(payload) - {"expected_revision", "value_added"} \
                or "value_added" not in payload:
            raise FinanceValidationError("增值费内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        value_added = parse_value_added(payload.get("value_added"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT status, revision FROM finance_delivery_fee_rules WHERE id=%s FOR UPDATE", (rule_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("没有找到这版派送费规则。")
            if row["status"] != "active":
                raise FinanceError("DELIVERY_RULE_RETIRED", "这版规则已经作废。")
            if int(row["revision"]) != revision:
                raise FinanceError("DELIVERY_RULE_CHANGED", "规则已被别人修改，请刷新后重试。")
            cursor.execute("UPDATE finance_delivery_fee_rules SET value_added_json=%s, revision=revision+1 WHERE id=%s",
                           (None if value_added is None else json_text(value_added), rule_id))
            return {"id": rule_id, "revision": revision + 1}

        return self._write(request_id=request_id, action="delivery_rule_value_added", target_type="delivery_fee_rule",
                           target_id=rule_id, payload=dict(payload), actor=actor, work=work)

    def retire_delivery_rule(self, rule_id: int, payload: Mapping[str, Any], *, request_id: Any,
                             actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, Mapping) or set(payload) - {"expected_revision"}:
            raise FinanceValidationError("作废内容无效。")
        revision = expected_revision(payload.get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT status, revision FROM finance_delivery_fee_rules WHERE id=%s FOR UPDATE", (rule_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("没有找到这版派送费规则。")
            if row["status"] != "active":
                raise FinanceError("DELIVERY_RULE_RETIRED", "这版规则已经作废。")
            if int(row["revision"]) != revision:
                raise FinanceError("DELIVERY_RULE_CHANGED", "规则已被别人修改，请刷新后重试。")
            cursor.execute("SELECT tracking_number FROM finance_delivery_bill_items WHERE delivery_rule_id=%s"
                           " AND status='confirmed' LIMIT 1", (rule_id,))
            if fetchone(cursor):
                raise FinanceError("DELIVERY_RULE_IN_USE", "已有确认的单用了这版规则，不能作废；请新增一版执行日期更晚的规则。")
            cursor.execute("UPDATE finance_delivery_fee_rules SET status='retired', retired_by=%s,"
                           " retired_at=CURRENT_TIMESTAMP(6), revision=revision+1 WHERE id=%s", (actor.label, rule_id))
            return {"id": rule_id, "revision": revision + 1}

        return self._write(request_id=request_id, action="delivery_rule_retire", target_type="delivery_fee_rule",
                           target_id=rule_id, payload=dict(payload), actor=actor, work=work)

    # -- 每单 --------------------------------------------------------------------------------

    @staticmethod
    def _lock_item(cursor: Any, tracking_number: str) -> dict[str, Any] | None:
        cursor.execute("SELECT status, revision, value_added_total, extra_fee, extra_fee_reason, driver_id, settlement_id,"
                       " delivery_rule_id, entry_source, driver_edited"
                       " FROM finance_delivery_bill_items WHERE tracking_number=%s FOR UPDATE", (tracking_number,))
        return fetchone(cursor)

    @staticmethod
    def _check_revision(row: Mapping[str, Any] | None, expected: int | None) -> None:
        current = None if row is None else int(row["revision"])
        if current != expected:
            raise FinanceError("DELIVERY_BILL_CHANGED", "这单已被别人修改，请重新查询后再操作。")

    def confirm_delivery_bill(self, row: Mapping[str, Any], *, request_id: Any, actor: FinanceActor,
                              reconfirm: bool = False) -> dict[str, Any]:
        """确认一单：``row`` 是 Agent 本次查询快照里的账单行（服务端组成，不来自浏览器）。

        ``reconfirm``（2026-12-03 用户：先保存后又补申请了增值费，要能刷新补上）：``row`` 是把已确认单
        当作未确认、按融辉最新数据和当前规则重算的行；只允许已确认、没进结算单且版本没变的单，
        在同一事务里用新金额覆盖确认记录（相当于撤销再确认，其他增值费照旧）。"""
        tracking_number = row["tracking_number"]
        if not row.get("can_confirm"):
            reason = "；".join(row.get("problems") or ()) or "这单现在不能确认。"
            raise FinanceError("DELIVERY_BILL_NOT_CONFIRMABLE", reason)
        arrival = dt.date.fromisoformat(row["arrival_date"])

        def work(cursor: Any) -> dict[str, Any]:
            item = self._lock_item(cursor, tracking_number)
            if item and item["entry_source"] == "manual":
                raise FinanceError("DELIVERY_MANUAL_LOCKED", "手工单请在司机结算里填写费用。")
            if reconfirm:
                if item and item["driver_edited"]:
                    raise FinanceError("DELIVERY_MANUAL_LOCKED", "手工单或已手改的结算行不能自动重算。")
                if item is None or item["status"] != "confirmed":
                    raise FinanceError("DELIVERY_BILL_NOT_CONFIRMED", "这单还没有确认，不需要刷新。")
                if item["settlement_id"] is not None:
                    raise FinanceError("DELIVERY_BILL_SETTLED",
                                       f"这单已在司机结算单 #{item['settlement_id']} 里，不能刷新；要改请先作废那张结算单。")
            self._check_revision(item, row.get("item_revision"))
            if not reconfirm and item is not None and item["status"] == "confirmed":
                raise FinanceError("DELIVERY_BILL_CONFIRMED", "这单已确认。")
            driver_now = None if item is None or item["driver_id"] is None else int(item["driver_id"])
            # 增值费按适用规则勾选的类型算（2026-12-04）：规则或它的勾选变了就要重新查询。
            if self._applicable_rule_revision(cursor, arrival, driver_now) != (
                    row.get("value_added_rule_id"), row.get("value_added_rule_revision")):
                raise FinanceError("DELIVERY_RULE_CHANGED", "派送费规则或勾选的增值费已变化，请重新查询后再确认。")
            if row.get("no_delivery_fee"):
                if row.get("delivery_fee") is not None or row.get("delivery_rule_id") is not None:
                    raise FinanceError("DELIVERY_BILL_CHANGED", "这单的派送费口径已变化，请重新查询后再确认。")
                fee, rule_id = None, None
            else:
                driver_id = None if item is None or item["driver_id"] is None else int(item["driver_id"])
                rule = self._applicable_rule(cursor, arrival, driver_id)
                if rule is None or row.get("delivery_rule_id") is None or rule != int(row["delivery_rule_id"]):
                    raise FinanceError("DELIVERY_RULE_CHANGED", "派送费规则已变化，请重新查询后再确认。")
                fee, rule_id = Decimal(row["delivery_fee"]), int(row["delivery_rule_id"])
            value_added = Decimal(row["value_added_total"])
            extra = Decimal("0") if item is None else Decimal(str(item["extra_fee"] or 0))
            if Decimal(row.get("extra_fee") or "0") != extra:
                raise FinanceError("DELIVERY_BILL_CHANGED", "这单的其他增值费已变化，请重新查询后再确认。")
            if item:
                check_claimed_fees(cursor, driver_now, {tracking_number: (extra, item["extra_fee_reason"])})
            payable = (fee or Decimal("0")) + value_added + extra
            if Decimal(row["payable_total"]) != payable:
                raise FinanceError("DELIVERY_BILL_CHANGED", "这单的应付金额已变化，请重新查询后再确认。")
            confirm = (row["date_source"], Decimal(row["ronghui_amount"]), json_text(row["ronghui_types"]),
                       None if row["settlement_weight"] is None else Decimal(row["settlement_weight"]), row.get("pieces"),
                       fee, rule_id, json_text(row["delivery_steps"]), value_added, payable, actor.label)
            if item is None:
                cursor.execute("INSERT INTO finance_delivery_bill_items (tracking_number, arrival_date, status,"
                               " date_source, ronghui_amount, ronghui_detail_json, settlement_weight, pieces, delivery_fee, delivery_rule_id,"
                               " delivery_steps_json, value_added_total, payable_total, confirmed_by, confirmed_at)"
                               " VALUES (%s, %s, 'confirmed', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP(6))",
                               (tracking_number, arrival, *confirm))
                revision = 1
            else:
                cursor.execute("UPDATE finance_delivery_bill_items SET status='confirmed', arrival_date=%s, date_source=%s, ronghui_amount=%s,"
                               " ronghui_detail_json=%s, settlement_weight=%s, pieces=%s, delivery_fee=%s, delivery_rule_id=%s,"
                               " delivery_steps_json=%s, value_added_total=%s, payable_total=%s, confirmed_by=%s,"
                               " confirmed_at=CURRENT_TIMESTAMP(6), revision=revision+1 WHERE tracking_number=%s",
                               (arrival, *confirm, tracking_number))
                revision = int(item["revision"]) + 1
            return {"tracking_number": tracking_number, "revision": revision, "payable_total": format(payable, "f")}

        payload = {"tracking_number": tracking_number, "fingerprint": row["fingerprint"]}
        action = "delivery_bill_reconfirm" if reconfirm else "delivery_bill_confirm"
        return self._write(request_id=request_id, action=action, target_type="delivery_bill",
                           target_id=tracking_number, payload=payload, actor=actor, work=work)

    def confirm_delivery_bills(self, rows: Sequence[Mapping[str, Any]], *, request_id: Any,
                               actor: FinanceActor) -> dict[str, Any]:
        """确认多单；每单一个事务，请求标识按单号派生，重复提交只回放结果。"""
        if not 1 <= len(rows) <= MAX_BATCH:
            raise FinanceValidationError(f"一次最多确认 {MAX_BATCH} 单。")
        canonical = parse_request_id(request_id)
        results = []
        for row in rows:
            code = row["tracking_number"]
            try:
                result = self.confirm_delivery_bill(row, request_id=_derived(canonical, f"delivery:{code}"), actor=actor)
                results.append({"tracking_number": code, "ok": True, **result})
            except FinanceError as exc:
                results.append({"tracking_number": code, "ok": False, "error_code": exc.code, "message": exc.message})
        succeeded = sum(1 for item in results if item["ok"])
        return {"results": results, "succeeded": succeeded, "failed": len(results) - succeeded}

    def refresh_delivery_bills(self, rows: Sequence[Mapping[str, Any]], *, request_id: Any,
                               actor: FinanceActor) -> dict[str, dict[str, Any]]:
        """按最新数据重新确认多单（``delivery_bills.refresh_plan`` 选出的行）；每单一个事务，按单号给结果。"""
        if len(rows) > MAX_BATCH:
            raise FinanceValidationError(f"一次最多刷新 {MAX_BATCH} 单。")
        canonical = parse_request_id(request_id)
        results: dict[str, dict[str, Any]] = {}
        for row in rows:
            code = row["tracking_number"]
            try:
                results[code] = {"ok": True, **self.confirm_delivery_bill(
                    row, request_id=_derived(canonical, f"delivery-refresh:{code}"), actor=actor, reconfirm=True)}
            except FinanceError as exc:
                results[code] = {"ok": False, "error_code": exc.code, "message": exc.message}
        return results

    def save_delivery_extra_fee(self, row: Mapping[str, Any], payload: Mapping[str, Any], *, request_id: Any,
                                actor: FinanceActor) -> dict[str, Any]:
        """录入其他增值费（2026-12-03）：``row`` 是 Agent 本次查询快照里的行；只能在确认前改，已进结算单的不能改。"""
        amount, reason = parse_extra_fee(payload)
        tracking_number = row["tracking_number"]
        arrival = dt.date.fromisoformat(row["arrival_date"])

        def work(cursor: Any) -> dict[str, Any]:
            item = self._lock_item(cursor, tracking_number)
            self._check_revision(item, row.get("item_revision"))
            if item and item["entry_source"] == "manual":
                raise FinanceError("DELIVERY_MANUAL_LOCKED", "手工单请在司机结算里填写费用。")
            if item is not None and item["settlement_id"] is not None:
                raise FinanceError("DELIVERY_BILL_SETTLED",
                                   f"这单已在司机结算单 #{item['settlement_id']} 里，不能改其他增值费；要改请先作废那张结算单。")
            if item is not None and item["status"] == "confirmed":
                raise FinanceError("DELIVERY_BILL_CONFIRMED", "这单已确认，其他增值费已锁定；要改请先撤销确认。")
            if item is None:
                cursor.execute("INSERT INTO finance_delivery_bill_items (tracking_number, arrival_date, date_source, status, extra_fee,"
                               " extra_fee_reason, extra_fee_by, extra_fee_at) VALUES (%s, %s, %s, 'open', %s, %s, %s,"
                               " CURRENT_TIMESTAMP(6))", (tracking_number, arrival, row["date_source"], amount, reason, actor.label))
                revision = 1
            else:
                check_claimed_fees(cursor, item["driver_id"], {tracking_number: (amount, reason)})
                cursor.execute("UPDATE finance_delivery_bill_items SET arrival_date=%s, date_source=%s,"
                               " extra_fee=%s, extra_fee_reason=%s, extra_fee_by=%s,"
                               " extra_fee_at=CURRENT_TIMESTAMP(6), revision=revision+1 WHERE tracking_number=%s",
                               (arrival, row["date_source"], amount, reason, actor.label, tracking_number))
                revision = int(item["revision"]) + 1
            return {"tracking_number": tracking_number, "revision": revision, "extra_fee": format(amount, "f"),
                    "extra_fee_reason": reason}

        return self._write(request_id=request_id, action="delivery_bill_extra_fee", target_type="delivery_bill",
                           target_id=tracking_number,
                           payload={"tracking_number": tracking_number, "item_revision": row.get("item_revision"),
                                    "amount": format(amount, "f"), "reason": reason},
                           actor=actor, work=work)

    def revoke_delivery_bill(self, tracking_number: str, payload: Mapping[str, Any], *, request_id: Any,
                             actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, Mapping) or set(payload) - {"expected_revision"}:
            raise FinanceValidationError("撤销内容无效。")
        revision = expected_revision(payload.get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            item = self._lock_item(cursor, tracking_number)
            if item is None or item["status"] != "confirmed":
                raise FinanceError("DELIVERY_BILL_NOT_CONFIRMED", "这单还没有确认。")
            self._check_revision(item, revision)
            if item["settlement_id"] is not None:
                raise FinanceError("DELIVERY_BILL_SETTLED",
                                   f"这单已在司机结算单 #{item['settlement_id']} 里，不能撤销确认；要改请先作废那张结算单。")
            if item["entry_source"] == "manual":
                raise FinanceError("DELIVERY_MANUAL_LOCKED", "手工结算行请在司机结算列表修改。")
            owner = draft_owners(cursor, [tracking_number]).get(tracking_number)
            if owner:
                raise occupied(owner)
            cursor.execute("UPDATE finance_delivery_bill_items SET status='open', ronghui_amount=NULL, ronghui_detail_json=NULL,"
                           " settlement_weight=NULL, pieces=NULL, delivery_fee=NULL, delivery_rule_id=NULL,driver_to_pay=NULL,driver_edited=0,"
                           " manual_json=JSON_REMOVE(manual_json,'$.driver_fee_manual'),"
                           " delivery_steps_json=NULL, value_added_total=0, payable_total=NULL, confirmed_by=NULL,"
                           " confirmed_at=NULL,"
                           " revision=revision+1 WHERE tracking_number=%s", (tracking_number,))
            return {"tracking_number": tracking_number, "revision": revision + 1}

        return self._write(request_id=request_id, action="delivery_bill_revoke", target_type="delivery_bill",
                           target_id=tracking_number, payload={"tracking_number": tracking_number, **payload},
                           actor=actor, work=work)

    # -- 司机（2026-12-01：只登记名字，可停用、不删除）-----------------------------------------

    @staticmethod
    def _driver_row(cursor: Any, driver_id: int, *, active: bool = False) -> dict[str, Any]:
        cursor.execute("SELECT id, name, status, service_role, revision FROM finance_delivery_drivers WHERE id=%s FOR SHARE", (driver_id,))
        return DeliveryBillsMixin._check_driver(fetchone(cursor), active=active)

    @staticmethod
    def _check_driver(row: dict[str, Any] | None, *, active: bool) -> dict[str, Any]:
        if row is None:
            raise FinanceNotFoundError("没有找到这位司机。", code="DELIVERY_DRIVER_NOT_FOUND")
        if active and row["status"] != "active":
            raise FinanceError("DELIVERY_DRIVER_DISABLED", f"司机“{row['name']}”已停用，请先启用。")
        if active and row.get("service_role") == "pickup":
            raise FinanceError("DELIVERY_DRIVER_ROLE", "这位司机仅接货，请先在司机档案开通派件。")
        return row

    @staticmethod
    def _applicable_rule(cursor: Any, day: dt.date, driver_id: int | None) -> int | None:
        """库里按计费日期选规则（与 ``select_delivery_rule`` 同一口径）：司机自己的优先，没有用默认。"""
        scopes = ([driver_id] if driver_id is not None else []) + [None]
        for scope in scopes:
            cursor.execute("SELECT id FROM finance_delivery_fee_rules WHERE status='active' AND driver_scope=%s"
                           " AND effective_from<=%s ORDER BY effective_from DESC LIMIT 1 FOR SHARE", (scope or 0, day))
            row = fetchone(cursor)
            if row is not None:
                return int(row["id"])
        return None

    @staticmethod
    def _applicable_rule_revision(cursor: Any, day: dt.date, driver_id: int | None) -> tuple[int | None, int | None]:
        """同 ``_applicable_rule``，另给出这版的修改版本（勾选的增值费改过会加 1）。"""
        rule_id = DeliveryBillsMixin._applicable_rule(cursor, day, driver_id)
        if rule_id is None:
            return None, None
        cursor.execute("SELECT revision FROM finance_delivery_fee_rules WHERE id=%s FOR SHARE", (rule_id,))
        return rule_id, int(fetchone(cursor)["revision"])

    def delivery_drivers(self) -> list[dict[str, Any]]:
        """全部司机，带名下未结算的单数（已确认 / 没确认）、已确认未结算的应付合计和单独规则的版本数。"""
        def read(cursor: Any) -> list[dict[str, Any]]:
            cursor.execute("SELECT id, name, status, driver_type, service_role, created_by, created_at, updated_by, updated_at, revision"
                           " FROM finance_delivery_drivers ORDER BY status, name")
            drivers = fetchall(cursor)
            cursor.execute("SELECT driver_id, status, COUNT(*) AS n, SUM(payable_total) AS payable"
                           " FROM finance_delivery_bill_items WHERE driver_id IS NOT NULL AND settlement_id IS NULL"
                           " GROUP BY driver_id, status")
            counts: dict[int, dict[str, Any]] = {}
            for row in fetchall(cursor):
                bucket = counts.setdefault(int(row["driver_id"]), {})
                bucket[row["status"]] = (int(row["n"]), row["payable"])
            cursor.execute("SELECT driver_id, COUNT(*) AS n FROM finance_delivery_fee_rules"
                           " WHERE driver_id IS NOT NULL AND status='active' GROUP BY driver_id")
            own_rules = {int(row["driver_id"]): int(row["n"]) for row in fetchall(cursor)}
            result = []
            for row in drivers:
                bucket = counts.get(int(row["id"]), {})
                confirmed = bucket.get("confirmed", (0, None))
                result.append({"id": int(row["id"]), "name": row["name"], "status": row["status"],
                               "driver_type": row["driver_type"], "service_role": row["service_role"],
                               "created_by": row["created_by"], "created_at": _iso(row["created_at"]),
                               "updated_by": row.get("updated_by"), "updated_at": _iso(row.get("updated_at")),
                               "revision": int(row["revision"]), "unsettled_confirmed": confirmed[0],
                               "unsettled_payable": _amount(confirmed[1] or 0),
                               "unconfirmed": bucket.get("open", (0, None))[0],
                               "own_rule_count": own_rules.get(int(row["id"]), 0)})
            return result

        return self._read(read)

    def create_delivery_driver(self, payload: Mapping[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, Mapping) or set(payload) - {"name", "driver_type", "service_role"}:
            raise FinanceValidationError("司机内容无效。")
        name = parse_driver_name(payload.get("name"))
        profile = {"driver_type": "fixed", "service_role": "both", **_profile(payload)}

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT id FROM finance_delivery_drivers WHERE name=%s FOR UPDATE", (name,))
            if fetchone(cursor):
                raise FinanceError("DELIVERY_DRIVER_NAME_TAKEN", f"已有叫“{name}”的司机。")
            cursor.execute("INSERT INTO finance_delivery_drivers (name, created_by, driver_type, service_role)"
                           " VALUES (%s,%s,%s,%s)", (name, actor.label, profile["driver_type"], profile["service_role"]))
            return {"id": int(cursor.lastrowid), "name": name, **profile, "status": "active", "revision": 1}

        return self._write(request_id=request_id, action="delivery_driver_create", target_type="delivery_driver",
                           target_id=name, payload={**payload, "name": name}, actor=actor, work=work)

    def update_delivery_driver(self, driver_id: int, payload: Mapping[str, Any], *, request_id: Any,
                               actor: FinanceActor) -> dict[str, Any]:
        """编辑姓名、类型、业务范围与启停状态。已分的单和结算单不受影响。"""
        if not isinstance(payload, Mapping) or set(payload) - {"name", "status", "driver_type", "service_role", "expected_revision"}:
            raise FinanceValidationError("司机内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        name = parse_driver_name(payload["name"]) if "name" in payload else None
        status = payload.get("status")
        if status is not None and status not in ("active", "disabled"):
            raise FinanceValidationError("司机状态无效。")
        profile = _profile(payload)
        if name is None and status is None and not profile:
            raise FinanceValidationError("没有要修改的内容。")

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT name, status, revision, driver_type, service_role FROM finance_delivery_drivers WHERE id=%s FOR UPDATE", (driver_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("没有找到这位司机。", code="DELIVERY_DRIVER_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("DELIVERY_DRIVER_CHANGED", "司机信息已被别人修改，请刷新后重试。")
            new_name = name or row["name"]
            if new_name != row["name"]:
                cursor.execute("SELECT id FROM finance_delivery_drivers WHERE name=%s AND id<>%s FOR UPDATE",
                               (new_name, driver_id))
                if fetchone(cursor):
                    raise FinanceError("DELIVERY_DRIVER_NAME_TAKEN", f"已有叫“{new_name}”的司机。")
            new_status = status or row["status"]
            updated = {"driver_type": row["driver_type"], "service_role": row["service_role"], **profile}
            cursor.execute("UPDATE finance_delivery_drivers SET name=%s,status=%s,driver_type=%s,service_role=%s,"
                           " updated_by=%s,revision=revision+1 WHERE id=%s",
                           (new_name, new_status, updated["driver_type"], updated["service_role"], actor.label, driver_id))
            return {"id": driver_id, "name": new_name, **updated, "status": new_status, "revision": revision + 1}

        return self._write(request_id=request_id, action="delivery_driver_update", target_type="delivery_driver",
                           target_id=driver_id, payload=dict(payload), actor=actor, work=work)

    # -- 分给司机 -----------------------------------------------------------------------------

    def assign_delivery_drivers(self, rows: Sequence[Mapping[str, Any]], driver_id: int | None, *, request_id: Any,
                                actor: FinanceActor) -> dict[str, Any]:
        """把账单行分给司机（``driver_id`` 为空＝取消分配）；``rows`` 是 Agent 本次查询快照里的行。

        没确认的单随便改；已确认的单只有在新司机适用的派送费规则与确认时用的一样（或这单不算派送费）
        时才能改，否则要先撤销确认；已进司机结算单的单不能改。每单单独给结果，一单不行不影响其他单。"""
        if not 1 <= len(rows) <= MAX_BATCH:
            raise FinanceValidationError(f"一次最多分配 {MAX_BATCH} 单。")

        def work(cursor: Any) -> dict[str, Any]:
            name = self._driver_row(cursor, driver_id, active=True)["name"] if driver_id is not None else None
            results = []
            for row in rows:
                code = row["tracking_number"]

                def fail(error_code: str, message: str, code: str = code) -> None:
                    results.append({"tracking_number": code, "ok": False, "error_code": error_code, "message": message})

                item = self._lock_item(cursor, code)
                if (None if item is None else int(item["revision"])) != row.get("item_revision"):
                    fail("DELIVERY_BILL_CHANGED", "这单已被别人修改，请重新查询后再分。")
                    continue
                if item is not None and item["settlement_id"] is not None:
                    fail("DELIVERY_BILL_SETTLED", f"这单已在司机结算单 #{item['settlement_id']} 里，不能改分配。")
                    continue
                current = None if item is None or item["driver_id"] is None else int(item["driver_id"])
                if current == driver_id:
                    results.append({"tracking_number": code, "ok": True, "unchanged": True})
                    continue
                if item:
                    try:
                        check_claimed_fees(cursor, driver_id, {code: (item["extra_fee"], item["extra_fee_reason"])})
                    except FinanceError as exc:
                        fail(exc.code, exc.message)
                        continue
                if item and item["entry_source"] == "manual" and (item["status"] == "open" or driver_id is None):
                    fail("DELIVERY_MANUAL_LOCKED", "手工单须保留司机，待填单请在司机结算中处理。")
                    continue
                if item and item["status"] == "confirmed":
                    owner = draft_owners(cursor, [code]).get(code)
                    if owner:
                        error = occupied(owner)
                        fail(error.code, error.message)
                        continue
                if item is not None and item["status"] == "confirmed" and item["delivery_rule_id"] is not None:
                    arrival = dt.date.fromisoformat(row["arrival_date"])
                    if self._applicable_rule(cursor, arrival, driver_id) != int(item["delivery_rule_id"]):
                        fail("DELIVERY_BILL_CONFIRMED",
                             "这单已确认，换司机后派送费规则不同；请先撤销确认再分。")
                        continue
                if item is None:
                    cursor.execute("INSERT INTO finance_delivery_bill_items (tracking_number, arrival_date, date_source, status,"
                                   " driver_id, assigned_by, assigned_at) VALUES (%s, %s, %s, 'open', %s, %s,"
                                   " CURRENT_TIMESTAMP(6))",
                                   (code, dt.date.fromisoformat(row["arrival_date"]), row["date_source"], driver_id, actor.label))
                else:
                    cursor.execute("UPDATE finance_delivery_bill_items SET driver_id=%s, assigned_by=%s,"
                                   " arrival_date=IF(status='open',%s,arrival_date),date_source=IF(status='open',%s,date_source),"
                                   " assigned_at=CURRENT_TIMESTAMP(6), revision=revision+1 WHERE tracking_number=%s",
                                   (driver_id, actor.label, row["arrival_date"], row["date_source"], code))
                results.append({"tracking_number": code, "ok": True})
            succeeded = sum(1 for item in results if item["ok"])
            return {"driver_id": driver_id, "driver_name": name, "results": results, "succeeded": succeeded,
                    "failed": len(results) - succeeded}

        payload = {"driver_id": driver_id, "rows": [[row["tracking_number"], row.get("item_revision")] for row in rows]}
        return self._write(request_id=request_id, action="delivery_bill_assign", target_type="delivery_driver",
                           target_id=driver_id or 0, payload=payload, actor=actor, work=work)

    # -- 司机结算单 ---------------------------------------------------------------------------

    def driver_settlement_candidates(self, driver_id: int, start: dt.date | None = None,
                                     end: dt.date | None = None, draft_id: int | None = None, *,
                                     include_ronghui: bool = False) -> dict[str, Any]:
        """司机名下还没结算的单：已确认的可以结算（金额是确认时记下的），没确认的列出来提醒。只读库，不读融辉。"""
        def read(cursor: Any) -> dict[str, Any]:
            driver = self._driver_row(cursor, driver_id)
            drafts = draft_list(cursor, driver_id)
            where, params = ["driver_id=%s", "settlement_id IS NULL"], [driver_id]
            if draft_id is not None:
                if not any(d["id"] == draft_id for d in drafts):
                    raise FinanceNotFoundError("该司机名下找不到这份草稿，请重新选择。")
                if start or end:
                    raise FinanceValidationError("查看草稿时请清除日期筛选。")
                where.append("tracking_number IN (SELECT tracking_number FROM finance_delivery_draft_items WHERE draft_id=%s)")
                params.append(draft_id)
            else:
                where.append("tracking_number NOT IN (SELECT tracking_number FROM finance_delivery_draft_items)")
            if start is not None:
                where.append("arrival_date>=%s")
                params.append(start)
            if end is not None:
                where.append("arrival_date<=%s")
                params.append(end)
            cursor.execute(f"SELECT {_ITEM_COLUMNS}, ronghui_detail_json FROM finance_delivery_bill_items"
                           f" WHERE {' AND '.join(where)} ORDER BY arrival_date, tracking_number", tuple(params))
            confirmed, pending, manual_pending = [], [], []
            totals = {"delivery": Decimal("0"), "value_added": Decimal("0"), "extra": Decimal("0"), "payable": Decimal("0"),
                      "to_pay": Decimal("0")}
            for row in fetchall(cursor):
                view = self._item_view(row)
                line = {key: view[key] for key in ("tracking_number", "arrival_date", "date_source", "pieces", "settlement_weight",
                                                   "entry_source", "driver_edited", "ronghui_amount",
                                                   "delivery_fee", "value_added_total", "extra_fee", "extra_fee_reason",
                                                   "payable_total", "confirmed_by",
                                                   "confirmed_at", "assigned_by", "assigned_at", "revision")}
                if draft_id is not None or include_ronghui:
                    # 扫码重开草稿与未分组导出共用保存的分项，普通未分组查询保持精简。
                    row["ronghui_detail_json"] = _load(row["ronghui_detail_json"])
                    line.update(ronghui_fee_fields(row["ronghui_detail_json"]))
                if row["status"] == "confirmed":
                    # 到付与生成结算单同一取法：确认时存下的融辉“派到付款”取反，只列出、不进应付（2026-12-08）。
                    to_pay = driver_to_pay(row)
                    line["to_pay_amount"] = _amount(to_pay)
                    totals["to_pay"] += to_pay
                    confirmed.append(line)
                    totals["delivery"] += Decimal(str(row["delivery_fee"] or 0))
                    totals["value_added"] += Decimal(str(row["value_added_total"] or 0))
                    totals["extra"] += Decimal(str(row["extra_fee"] or 0))
                    totals["payable"] += Decimal(str(row["payable_total"]))
                elif row["entry_source"] == "manual":
                    manual_pending.append({**line, "to_pay_amount": _amount(driver_to_pay(row)), "manual_pending": True})
                else:
                    pending.append({key: line[key] for key in ("tracking_number", "arrival_date", "date_source", "assigned_by",
                                                               "assigned_at")})
            return {"driver": {"id": int(driver["id"]), "name": driver["name"], "status": driver["status"]},
                    "confirmed": confirmed, "pending": pending, "manual_pending": manual_pending, "drafts": drafts,
                    "totals": {"count": len(confirmed), **{key: _amount(value) for key, value in totals.items()}}}

        return self._read(read)

    def create_driver_settlement(self, payload: Mapping[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """生成结算单：``items`` 是 ``[{tracking_number, revision}]``（页面看到的版本）；每单都必须仍是这位司机、
        已确认、没结算、版本没变，否则整张不生成。生成后这些单锁定（不能改分配、不能撤销确认）。"""
        if not isinstance(payload, Mapping) or set(payload) - {"driver_id", "items", "note", "draft_id", "draft_revision"}:
            raise FinanceValidationError("结算内容无效。")
        driver_id = parse_driver_id(payload.get("driver_id"))
        wanted = settlement_items(payload.get("items"))
        draft_id = draft_number(payload["draft_id"]) if "draft_id" in payload else None
        draft_revision = expected_revision(payload.get("draft_revision")) if draft_id else None
        if not draft_id and "draft_revision" in payload:
            raise FinanceValidationError("缺少草稿编号。")
        note = payload.get("note")
        if note is not None and (not isinstance(note, str) or len(note.strip()) > 200):
            raise FinanceValidationError("备注不能超过 200 个字符。")
        note = (note or "").strip() or None

        def work(cursor: Any) -> dict[str, Any]:
            driver = self._driver_row(cursor, driver_id)
            saved_note = note
            if draft_id:
                draft, members = lock_draft(cursor, driver_id, draft_id, draft_revision)
                name = draft["name"]
                source = draft["source_settlement_id"]
                if source and not name.startswith(f"修改 #{source}"):
                    name = f"原单 #{source} · {name}"
                if set(wanted) != members:
                    raise FinanceError("DELIVERY_DRAFT_CHANGED", "请核对完整草稿后整份结算，暂不结算的运单请先移出。")
                saved_note = name + (f" · {note}" if note else "")
                if len(saved_note) > 200:
                    raise FinanceValidationError("草稿名称与备注合计不能超过 200 个字符。")
            codes = sorted(wanted)
            rows: dict[str, dict[str, Any]] = {}
            for index in range(0, len(codes), 500):
                chunk = codes[index:index + 500]
                marks = ",".join(["%s"] * len(chunk))
                cursor.execute(f"SELECT {_ITEM_COLUMNS}, ronghui_detail_json FROM finance_delivery_bill_items"
                               f" WHERE tracking_number IN ({marks}) ORDER BY tracking_number FOR UPDATE", tuple(chunk))
                rows.update({row["tracking_number"]: row for row in fetchall(cursor)})
            marks = ",".join(["%s"] * len(codes))
            cursor.execute("SELECT book_id FROM finance_delivery_income WHERE book_id IS NOT NULL"
                           f" AND tracking_number IN ({marks}) FOR UPDATE", tuple(codes))
            if len({r["book_id"] for r in fetchall(cursor)}) > 1:
                raise FinanceValidationError("平台收入已归属不同公司，请按公司拆开结算。")
            problems = []
            for code in codes:
                row = rows.get(code)
                if row is None or row["driver_id"] is None or int(row["driver_id"]) != driver_id:
                    problems.append(f"{code} 不是分给这位司机的单")
                elif row["status"] != "confirmed":
                    problems.append(f"{code} 还没确认")
                elif row["settlement_id"] is not None:
                    problems.append(f"{code} 已在结算单 #{row['settlement_id']} 里")
                elif int(row["revision"]) != wanted[code]:
                    problems.append(f"{code} 已被别人修改")
            if problems:
                more = f" 等 {len(problems)} 单" if len(problems) > 5 else ""
                raise FinanceError("DELIVERY_SETTLEMENT_ITEMS_CHANGED",
                                   "这些单不能结算：" + "；".join(problems[:5]) + more + "。请刷新后重新选择。")
            if not draft_id:
                owners = draft_owners(cursor, codes)
                if owners:
                    raise occupied(next(iter(owners.values())))
            selected = [rows[code] for code in codes]
            check_claimed_fees(cursor, driver_id, {
                code: (rows[code]["extra_fee"], rows[code]["extra_fee_reason"]) for code in codes
            })
            # 人工录入的到付只影响司机结算，融辉原明细保持不变。
            to_pay_by_code = {row["tracking_number"]: driver_to_pay(row) for row in selected}
            to_pay_total = sum(to_pay_by_code.values(), Decimal("0"))
            delivery = sum((Decimal(str(row["delivery_fee"] or 0)) for row in selected), Decimal("0"))
            value_added = sum((Decimal(str(row["value_added_total"] or 0)) for row in selected), Decimal("0"))
            extra = sum((Decimal(str(row["extra_fee"] or 0)) for row in selected), Decimal("0"))
            payable = sum((Decimal(str(row["payable_total"])) for row in selected), Decimal("0"))
            if payable != delivery + value_added + extra:
                raise FinanceError("DELIVERY_SETTLEMENT_MISMATCH", "应付合计与派送费＋增值费＋其他增值费对不上，请核对确认记录。")
            days = [row["arrival_date"] for row in selected]
            cursor.execute("INSERT INTO finance_delivery_driver_settlements (driver_id, item_count, delivery_total,"
                           " value_added_total, extra_fee_total, payable_total, to_pay_total, arrival_from, arrival_to, note,"
                           " created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                           (driver_id, len(selected), delivery, value_added, extra, payable, to_pay_total, min(days), max(days),
                            saved_note, actor.label))
            settlement_id = int(cursor.lastrowid)
            cursor.executemany("INSERT INTO finance_delivery_driver_settlement_lines (settlement_id, tracking_number,"
                               " arrival_date, date_source, pieces, settlement_weight, delivery_fee, value_added_total, extra_fee,"
                               " extra_fee_reason, payable_total, to_pay_amount, confirmed_by, confirmed_at)"
                               " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                               [(settlement_id, row["tracking_number"], row["arrival_date"], row["date_source"], row["pieces"],
                                 row["settlement_weight"], row["delivery_fee"], row["value_added_total"],
                                 row["extra_fee"] or 0, row["extra_fee_reason"] or "", row["payable_total"],
                                 to_pay_by_code[row["tracking_number"]], row["confirmed_by"],
                                 row["confirmed_at"]) for row in selected])
            for index in range(0, len(codes), 500):
                chunk = codes[index:index + 500]
                marks = ",".join(["%s"] * len(chunk))
                cursor.execute(f"UPDATE finance_delivery_bill_items SET settlement_id=%s, revision=revision+1"
                               f" WHERE tracking_number IN ({marks})", (settlement_id, *chunk))
            if draft_id:
                cursor.execute("DELETE FROM finance_delivery_drafts WHERE id=%s", (draft_id,))
            return {"id": settlement_id, "driver_id": driver_id, "driver_name": driver["name"], "item_count": len(selected),
                    "payable_total": _amount(payable)}

        return self._write(request_id=request_id, action="delivery_settlement_create", target_type="delivery_settlement",
                           target_id=driver_id, payload={"driver_id": driver_id, "items": sorted(wanted.items()),
                                                         "note": note, **({"draft_id": draft_id, "draft_revision": draft_revision}
                                                                          if draft_id else {})}, actor=actor, work=work)

    @staticmethod
    def _settlement_view(row: Mapping[str, Any]) -> dict[str, Any]:
        return {"id": int(row["id"]), "driver_id": int(row["driver_id"]), "driver_name": row.get("driver_name"),
                "status": row["status"], "item_count": int(row["item_count"]),
                "delivery_total": _amount(row["delivery_total"]), "value_added_total": _amount(row["value_added_total"]),
                "extra_fee_total": _amount(row["extra_fee_total"]),
                "payable_total": _amount(row["payable_total"]), "to_pay_total": _amount(row.get("to_pay_total")),
                "arrival_from": _iso(row["arrival_from"]),
                "arrival_to": _iso(row["arrival_to"]), "note": row.get("note"), "created_by": row["created_by"],
                "created_at": _iso(row["created_at"]), "paid_by": row.get("paid_by"), "paid_at": _iso(row.get("paid_at")), "payment_date": _iso(row.get("payment_date")),
                "voided_by": row.get("voided_by"), "voided_at": _iso(row.get("voided_at")),
                "revision": int(row["revision"])}

    _SETTLEMENT_SELECT = ("SELECT s.id, s.driver_id, d.name AS driver_name, s.status, s.item_count, s.delivery_total,"
                          " s.value_added_total, s.extra_fee_total, s.payable_total, s.to_pay_total, s.arrival_from, s.arrival_to, s.note, s.created_by,"
                          " s.created_at, s.paid_by, s.paid_at, s.payment_date, s.voided_by, s.voided_at, s.revision"
                          " FROM finance_delivery_driver_settlements s JOIN finance_delivery_drivers d ON d.id=s.driver_id")

    def driver_settlements(self, driver_id: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
        def read(cursor: Any) -> list[dict[str, Any]]:
            where = " WHERE s.driver_id=%s" if driver_id is not None else ""
            params = (driver_id,) if driver_id is not None else ()
            cursor.execute(f"{self._SETTLEMENT_SELECT}{where} ORDER BY s.id DESC LIMIT {int(limit)}", params)
            return [self._settlement_view(row) for row in fetchall(cursor)]

        return self._read(read)

    def driver_settlement(self, settlement_id: int) -> dict[str, Any]:
        def read(cursor: Any) -> dict[str, Any]:
            cursor.execute(f"{self._SETTLEMENT_SELECT} WHERE s.id=%s", (settlement_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("没有找到这张结算单。", code="DELIVERY_SETTLEMENT_NOT_FOUND")
            cursor.execute("SELECT tracking_number, arrival_date, date_source, pieces, settlement_weight, delivery_fee, value_added_total,"
                           " extra_fee, extra_fee_reason, payable_total, to_pay_amount, confirmed_by, confirmed_at"
                           " FROM finance_delivery_driver_settlement_lines"
                           " WHERE settlement_id=%s ORDER BY arrival_date, tracking_number", (settlement_id,))
            lines = [{"tracking_number": line["tracking_number"], "arrival_date": _iso(line["arrival_date"]),
                      "date_source": line["date_source"], "pieces": line["pieces"], "settlement_weight": _amount(line["settlement_weight"]),
                      "delivery_fee": _amount(line["delivery_fee"]), "value_added_total": _amount(line["value_added_total"]),
                      "extra_fee": _amount(line["extra_fee"]), "extra_fee_reason": line["extra_fee_reason"] or "",
                      "payable_total": _amount(line["payable_total"]), "to_pay_amount": _amount(line.get("to_pay_amount")),
                      "confirmed_by": line.get("confirmed_by"),
                      "confirmed_at": _iso(line.get("confirmed_at"))} for line in fetchall(cursor)]
            return {**self._settlement_view(row), "lines": lines}

        return self._read(read)

    def change_driver_settlement(self, settlement_id: int, action: str, payload: Mapping[str, Any], *, request_id: Any,
                                 actor: FinanceActor) -> dict[str, Any]:
        """``paid`` 旧入口拒绝写入，``void`` 作废并释放运单，``edit`` 将未付款单退回具名草稿并保留原单快照。"""
        if action not in ("paid", "void", "edit"):
            raise FinanceValidationError("结算单操作无效。")
        if not isinstance(payload, Mapping) or set(payload) - {"expected_revision"}:
            raise FinanceValidationError("结算单操作无效。")
        revision = expected_revision(payload.get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT status, revision, driver_id, item_count, payable_total, note"
                           " FROM finance_delivery_driver_settlements WHERE id=%s FOR UPDATE",
                           (settlement_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("没有找到这张结算单。", code="DELIVERY_SETTLEMENT_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("DELIVERY_SETTLEMENT_CHANGED", "结算单已被别人修改，请刷新后重试。")
            if row["status"] == "void":
                raise FinanceError("DELIVERY_SETTLEMENT_VOID", "这张结算单已作废。")
            if action == "paid":
                raise FinanceValidationError("请在财务账套登记实际付款日期、资金账户和流水。")
            if row["status"]=="paid":
                raise FinanceError("DELIVERY_SETTLEMENT_PAID","结算单已付款，只有未付款结算单可直接作废或修改。")
            cursor.execute("SELECT id FROM finance_driver_adjustments WHERE source_settlement_id=%s LIMIT 1 FOR UPDATE",(settlement_id,))
            if fetchone(cursor):
                raise FinanceError("DELIVERY_ADJUSTED","已产生司机补差，请核对关联单据。")
            if action=="void":
                cursor.execute("SELECT 1 FROM finance_voucher_sources WHERE kind='delivery' AND active_id=%s FOR UPDATE",(settlement_id,))
                if fetchone(cursor):
                    raise FinanceError("DELIVERY_SETTLEMENT_POSTED","已有有效财务凭证，请先处理原凭证。")
            draft_id = return_to_draft(cursor, settlement_id, row, actor) if action == "edit" else None
            cursor.execute("UPDATE finance_delivery_bill_items SET settlement_id=NULL, revision=revision+1"
                           " WHERE settlement_id=%s", (settlement_id,))
            released = int(cursor.rowcount or 0)
            if draft_id and released != row["item_count"]:
                raise FinanceError("DELIVERY_DRAFT_MISMATCH", "退回单数不符，已回滚。")
            cursor.execute("UPDATE finance_delivery_driver_settlements SET status='void', voided_by=%s,"
                           " voided_at=CURRENT_TIMESTAMP(6), revision=revision+1 WHERE id=%s", (actor.label, settlement_id))
            return {"id": settlement_id, "status": "void", "revision": revision + 1, "released": released,
                    **({"draft_id": draft_id} if draft_id else {})}

        return self._write(request_id=request_id, action=f"delivery_settlement_{action}", target_type="delivery_settlement",
                           target_id=settlement_id, payload=dict(payload), actor=actor, work=work)

    def delivery_driver_names(self, *, require_active: int | None = None) -> dict[int, str]:
        def read(cursor: Any) -> dict[int, str]:
            cursor.execute("SELECT id, name, status, service_role FROM finance_delivery_drivers")
            drivers = {int(row["id"]): row for row in fetchall(cursor)}
            if require_active is not None:
                self._check_driver(drivers.get(require_active), active=True)
            return {key: row["name"] for key, row in drivers.items()}

        return self._read(read)
