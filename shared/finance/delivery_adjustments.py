"""司机结算人工调整与规则日期预览。财务事件按请求编号保留变更前后值。"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from typing import Any, Mapping

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.delivery_bills import (
    MAX_SETTLEMENT_ITEMS, _money, parse_codes, parse_day, parse_driver_id, parse_extra_fee,
    select_delivery_rule, to_pay_from_types,
)
from shared.finance.delivery_drafts import check_claimed_fees, draft_number, draft_owners, lock_draft, settlement_items
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import FinanceActor, expected_revision

_FIELDS = {"arrival_date", "settlement_weight", "delivery_fee", "value_added_total", "extra_fee", "to_pay_amount"}
_LABELS = {"settlement_weight": "结算重量", "delivery_fee": "派送费", "value_added_total": "增值费", "to_pay_amount": "到付"}


def driver_to_pay(row):
    if row.get("driver_to_pay") is not None:
        return Decimal(str(row["driver_to_pay"]))
    detail = row.get("ronghui_detail_json")
    return to_pay_from_types(json.loads(detail) if isinstance(detail, (str, bytes)) else detail)


def _values(changes):
    if not isinstance(changes, Mapping) or not changes or set(changes) - (_FIELDS | {"extra_fee_reason"}):
        raise FinanceValidationError("请只修改日期、重量、费用或到付。")
    if ("extra_fee" in changes) != ("extra_fee_reason" in changes):
        raise FinanceValidationError("请同时核对其他增值费和原因。")
    parsed = {}
    for key, value in changes.items():
        if key == "extra_fee_reason":
            continue
        if not isinstance(value, str) or not value.strip():
            raise FinanceValidationError("请明确填写每项数值，没有费用时填 0。")
        if key != "arrival_date" and not re.fullmatch(r"\d{1,7}(?:\.\d{1,4})?", value):
            raise FinanceValidationError("重量和金额须为非负数，最多保留 4 位小数。")
        if key == "arrival_date":
            parsed[key] = parse_day(value, "计费日期")
            if parsed[key].year < 1000:
                raise FinanceValidationError("计费日期无效。")
        elif key == "extra_fee":
            parsed[key], parsed["extra_fee_reason"] = parse_extra_fee({"amount": value, "reason": changes["extra_fee_reason"]})
        else:
            parsed[key] = _money(value, _LABELS[key])
    return parsed


def _scope(payload, fields):
    if not isinstance(payload, Mapping) or (set(payload) - {"draft_id", "draft_revision"}) != (fields | {"driver_id"}):
        raise FinanceValidationError("请核对司机和结算行内容。")
    driver = parse_driver_id(payload["driver_id"])
    if "draft_id" in payload or "draft_revision" in payload:
        return driver, draft_number(payload.get("draft_id")), expected_revision(payload.get("draft_revision"))
    return driver, None, None


def _payable(values):
    return (values["delivery_fee"] or Decimal("0")) + values["value_added_total"] + values["extra_fee"]


def _manual_total(values):
    if any(values.get(key) is None for key in ("arrival_date", "delivery_fee", "value_added_total")):
        return None
    return _payable(values)


def _audit(values):
    return {key: None if value is None else str(value) for key, value in values.items()}


def _date_impact(cursor, rule_id, payload, *, lock):
    fields = {"expected_revision", "effective_from"} | ({"preview_hash"} if lock else set())
    if not isinstance(payload, Mapping) or set(payload) != fields:
        raise FinanceValidationError("请先预览执行日期的影响范围。")
    day = parse_day(payload["effective_from"], "执行日期")
    if day.year < 1000:
        raise FinanceValidationError("执行日期无效。")
    revision = expected_revision(payload["expected_revision"])
    suffix = " FOR UPDATE" if lock else ""
    cursor.execute("SELECT id,driver_id,effective_from,status,revision FROM finance_delivery_fee_rules"
                   " WHERE status='active' ORDER BY id" + suffix)
    rules = fetchall(cursor)
    current = next((r for r in rules if r["id"] == rule_id), None)
    if not current:
        raise FinanceNotFoundError("未找到在用的派送费规则，请刷新。")
    if current["revision"] != revision:
        raise FinanceError("DELIVERY_RULE_CHANGED", "规则已变化，请重新打开后再修改。")
    previous = current["effective_from"]
    if day == previous:
        raise FinanceValidationError("请选择与原来不同的执行日期。")
    scope = current["driver_id"]
    if any(r["driver_id"] == scope and r["effective_from"] == day for r in rules):
        raise FinanceError("DELIVERY_RULE_DATE_TAKEN", "这套规则在该日期已有在用版本，请换个日期。")
    future = [{**r, "effective_from": day} if r["id"] == rule_id else r for r in rules]
    cursor.execute("SELECT tracking_number,arrival_date,driver_id,status,revision FROM finance_delivery_bill_items"
                   " WHERE arrival_date >= %s AND arrival_date < %s AND entry_source='ronghui'"
                   + (" AND driver_id=%s" if scope is not None else "") + " ORDER BY tracking_number" + suffix,
                   (*sorted([day, previous]), *((scope,) if scope is not None else ())))
    affected = []
    confirmed = 0
    for row in fetchall(cursor):
        args = (row["arrival_date"], row["driver_id"])
        before, after = [(select_delivery_rule(group, *args) or {}).get("id") for group in (rules, future)]
        if before != after:
            affected.append((row["tracking_number"], row["revision"], before, after))
            confirmed += int(row["status"] == "confirmed")
    preview = {"id": rule_id, "previous": previous.isoformat(), "effective_from": day.isoformat(),
               "affected": len(affected), "confirmed": confirmed, "revision": revision}
    digest = hashlib.sha256(json_text([preview, affected]).encode()).hexdigest()
    return {**preview, "preview_hash": digest}


class DeliveryAdjustmentsMixin:
    def preview_delivery_rule_date(self, rule_id, payload):
        return self._read(lambda cursor: _date_impact(cursor, rule_id, payload, lock=False))

    def update_delivery_rule_date(self, rule_id, payload, *, request_id, actor):
        def work(cursor):
            impact = _date_impact(cursor, rule_id, payload, lock=True)
            if payload["preview_hash"] != impact["preview_hash"]:
                raise FinanceError("DELIVERY_RULE_CHANGED", "影响范围已变化，请重新预览后再保存。")
            cursor.execute("UPDATE finance_delivery_fee_rules SET effective_from=%s,revision=revision+1 WHERE id=%s",
                           (impact["effective_from"], rule_id))
            return {**impact, "revision": impact["revision"] + 1}

        return self._write(request_id=request_id, action="delivery_rule_date", target_type="delivery_fee_rule",
                           target_id=rule_id, payload=payload, actor=actor, work=work)

    def add_manual_delivery(self, payload: Mapping[str, Any], *, request_id: Any, actor: FinanceActor):
        driver, draft, revision = _scope(payload, _FIELDS | {"tracking_number", "confirmed", "extra_fee_reason"})
        codes = parse_codes([payload["tracking_number"]])
        if not codes or payload["confirmed"] is not True:
            raise FinanceValidationError("请人工核实单号和司机结算金额后确认存入。")
        code = codes[0]
        data = _values({k: payload[k] for k in _FIELDS | {"extra_fee_reason"}})
        total = _payable(data)

        def work(cursor):
            self._driver_row(cursor, driver, active=True)
            if draft:
                _, members = lock_draft(cursor, driver, draft, revision)
                if len(members) >= MAX_SETTLEMENT_ITEMS:
                    raise FinanceValidationError("草稿已满，请另建草稿。")
            if self._lock_item(cursor, code):
                raise FinanceError("DELIVERY_ALREADY_EXISTS", "这单已有记录，请核对原司机、草稿或结算单，不能重复存入。")
            cursor.execute("INSERT INTO finance_delivery_bill_items (tracking_number,entry_source,arrival_date,date_source,status,"
                           " driver_id,assigned_by,assigned_at,settlement_weight,delivery_fee,value_added_total,"
                           " extra_fee,extra_fee_reason,extra_fee_by,extra_fee_at,driver_to_pay,payable_total,"
                           " confirmed_by,confirmed_at,delivery_steps_json) VALUES"
                           " (%s,'manual',%s,'manual','confirmed',%s,%s,NOW(6),%s,%s,%s,%s,%s,%s,NOW(6),%s,%s,%s,NOW(6),%s)",
                           (code, data["arrival_date"], driver, actor.label, data["settlement_weight"], data["delivery_fee"],
                            data["value_added_total"], data["extra_fee"], data["extra_fee_reason"], actor.label,
                            data["to_pay_amount"], total, actor.label, json_text(["人工核实后补录的司机结算行。"])))
            if draft:
                cursor.execute("INSERT INTO finance_delivery_draft_items (draft_id,tracking_number) VALUES (%s,%s)",
                               (draft, code))
                cursor.execute("UPDATE finance_delivery_drafts SET revision=revision+1, updated_by=%s WHERE id=%s",
                               (actor.label, draft))
            return {"tracking_number": code, "driver_id": driver, "draft_id": draft, "payable_total": str(total),
                    "entry_source": "manual", "values": _audit(data)}

        return self._write(request_id=request_id, action="delivery_manual_add", target_type="delivery_bill",
                           target_id=code, payload=payload, actor=actor, work=work)

    def add_manual_batch(self, payload, previews, *, request_id, actor):
        """人工计费与平台实结分开落库。允许先保存待填行，完整行在人工确认后才参与结算。"""
        driver, draft, revision = _scope(payload, {"items", "snapshot_id", "confirmed"})
        items = payload["items"]
        if payload["confirmed"] is not True or not isinstance(items, list) or not 1 <= len(items) <= MAX_SETTLEMENT_ITEMS:
            raise FinanceValidationError(f"请人工核对后一次存入 1 至 {MAX_SETTLEMENT_ITEMS} 单。")
        by_code = {row["tracking_number"]: row for row in previews}
        lines = {}
        for item in items:
            if not isinstance(item, Mapping) or set(item) != {"tracking_number", "changes"}:
                raise FinanceValidationError("人工填费内容无效。")
            codes = parse_codes([item["tracking_number"]])
            if not codes or codes[0] in lines or codes[0] not in by_code:
                raise FinanceValidationError("单号重复或不在本次查询中，请重新核对。")
            code = codes[0]
            row = by_code[code]
            if row.get("item_revision") is not None:
                raise FinanceError("DELIVERY_ALREADY_EXISTS", f"{code} 已有记录，请核对原单，不能重复存入。")
            patch = {} if item["changes"] == {} else _values(item["changes"])
            data = {**row, "extra_fee": Decimal("0"), "extra_fee_reason": "", **patch}
            if "arrival_date" in patch:
                data["date_source"] = "manual"
            lines[code] = data

        def work(cursor):
            self._driver_row(cursor, driver, active=True)
            if draft:
                _, members = lock_draft(cursor, driver, draft, revision)
                if len(members) + len(lines) > MAX_SETTLEMENT_ITEMS:
                    raise FinanceValidationError("草稿已满，请另建草稿。")
            saved = []
            for code, data in sorted(lines.items()):
                if self._lock_item(cursor, code):
                    raise FinanceError("DELIVERY_ALREADY_EXISTS", f"{code} 已有记录，整批未保存，请重新核对。")
                total = _manual_total(data)
                ready = total is not None
                cursor.execute("INSERT INTO finance_delivery_bill_items"
                               " (tracking_number,entry_source,arrival_date,date_source,status,driver_id,assigned_by,"
                               " assigned_at,settlement_weight,pieces,delivery_fee,value_added_total,extra_fee,"
                               " extra_fee_reason,extra_fee_by,extra_fee_at,driver_to_pay,payable_total,confirmed_by,"
                               " confirmed_at,ronghui_amount,ronghui_detail_json,delivery_steps_json)"
                               " VALUES (%s,'manual',%s,%s,%s,%s,%s,NOW(6),%s,%s,%s,%s,%s,%s,%s,IF(%s,NOW(6),NULL),"
                               " %s,%s,%s,IF(%s,NOW(6),NULL),%s,%s,%s)",
                               (code, data["arrival_date"], data["date_source"], "confirmed" if ready else "open",
                                driver, actor.label, data["settlement_weight"], data["pieces"], data["delivery_fee"],
                                data["value_added_total"], data["extra_fee"], data["extra_fee_reason"],
                                actor.label if data["extra_fee"] else None, bool(data["extra_fee"]),
                                data["to_pay_amount"], total, actor.label if ready else None, ready,
                                data["ronghui_amount"], json_text(data["ronghui_types"]), json_text(["司机人工填费。"])))
                saved.append({"tracking_number": code, "revision": 1, "manual_pending": not ready,
                              "payable_total": str(total) if ready else None})
            if draft:
                cursor.executemany("INSERT INTO finance_delivery_draft_items (draft_id,tracking_number) VALUES (%s,%s)",
                                   [(draft, code) for code in sorted(lines)])
                cursor.execute("UPDATE finance_delivery_drafts SET revision=revision+1,updated_by=%s WHERE id=%s",
                               (actor.label, draft))
            return {"driver_id": driver, "draft_id": draft, "items": saved,
                    "pending": sum(1 for item in saved if item["manual_pending"])}

        return self._write(request_id=request_id, action="delivery_manual_batch", target_type="delivery_driver",
                           target_id=driver, payload=payload, actor=actor, work=work)

    def edit_delivery_candidates(self, payload: Mapping[str, Any], *, request_id: Any, actor: FinanceActor):
        driver, draft, revision = _scope(payload, {"items"})
        items = payload["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_SETTLEMENT_ITEMS or any(
                not isinstance(item, Mapping) or set(item) != {"tracking_number", "revision", "changes"} for item in items):
            raise FinanceValidationError(f"请一次修改 1 到 {MAX_SETTLEMENT_ITEMS} 单。")
        wanted = settlement_items([{k: item[k] for k in ("tracking_number", "revision")} for item in items])
        patches = {code: _values(item["changes"]) for code, item in zip(wanted, items)}
        codes = sorted(wanted)

        def work(cursor):
            self._driver_row(cursor, driver)
            if draft:
                _, members = lock_draft(cursor, driver, draft, revision)
                if not members.issuperset(codes):
                    raise FinanceError("DELIVERY_DRAFT_CHANGED", "运单已不在本草稿，未保存。")
            marks = ",".join(["%s"] * len(codes))
            cursor.execute("SELECT tracking_number,revision,arrival_date,settlement_weight,delivery_fee,value_added_total,"
                           " extra_fee,extra_fee_reason,payable_total,driver_to_pay,ronghui_detail_json,driver_edited,"
                           " status,entry_source FROM finance_delivery_bill_items WHERE driver_id=%s"
                           " AND (status='confirmed' OR entry_source='manual')"
                           f" AND settlement_id IS NULL AND tracking_number IN ({marks}) ORDER BY tracking_number FOR UPDATE",
                           (driver, *codes))
            rows = fetchall(cursor)
            if {r["tracking_number"]: r["revision"] for r in rows} != wanted or (not draft and draft_owners(cursor, codes)):
                raise FinanceError("DELIVERY_BILL_CHANGED", "单据归属、版本或结算状态已变，整批未保存，请刷新核对。")
            fees = {}
            for row in rows:
                code = row["tracking_number"]
                patch = patches[code]
                fees[code] = (patch.get("extra_fee", row["extra_fee"]), patch.get("extra_fee_reason", row["extra_fee_reason"]))
            check_claimed_fees(cursor, driver, fees)
            changes = []
            for row in rows:
                code = row["tracking_number"]
                before = {**row, "to_pay_amount": driver_to_pay(row)}
                patch = patches[code]
                after = {**before, **patch}
                total = _manual_total(after) if row["entry_source"] == "manual" else _payable(after)
                confirm = row["status"] == "open" and total is not None
                extra = "extra_fee" in patch
                driver_edited = row["driver_edited"] or bool(set(patch) - {"extra_fee", "extra_fee_reason"})
                cursor.execute("UPDATE finance_delivery_bill_items SET arrival_date=%s,date_source=IF(%s,'manual',date_source),"
                               " settlement_weight=%s,delivery_fee=%s,"
                               " value_added_total=%s,extra_fee=%s,extra_fee_reason=%s,driver_to_pay=%s,payable_total=%s,"
                               " extra_fee_by=IF(%s,%s,extra_fee_by),extra_fee_at=IF(%s,NOW(6),extra_fee_at),"
                               " manual_json=JSON_SET(COALESCE(manual_json,JSON_OBJECT()),'$.driver_fee_manual',"
                               " IF(%s,1,COALESCE(JSON_EXTRACT(manual_json,'$.driver_fee_manual'),driver_edited))),"
                               " status=IF(%s,'confirmed',status),confirmed_by=IF(%s,%s,confirmed_by),"
                               " confirmed_at=IF(%s,NOW(6),confirmed_at),"
                               " driver_edited=%s,fees_updated_by=%s,fees_updated_at=NOW(6),revision=revision+1"
                               " WHERE tracking_number=%s",
                               (after["arrival_date"], "arrival_date" in patch, after["settlement_weight"], after["delivery_fee"], after["value_added_total"],
                                after["extra_fee"], after["extra_fee_reason"], patch.get("to_pay_amount", row["driver_to_pay"]),
                                total, extra, actor.label, extra, "delivery_fee" in patch, confirm, confirm, actor.label,
                                confirm, driver_edited, actor.label, code))
                changes.append({"tracking_number": code, "before": _audit({k: before[k] for k in patch}),
                                "after": _audit(patch), "payable_total": str(total) if total is not None else None})
            if draft:
                cursor.execute("UPDATE finance_delivery_drafts SET revision=revision+1,updated_by=%s WHERE id=%s",
                               (actor.label, draft))
            return {"updated": len(changes), "driver_id": driver, "draft_id": draft, "changes": changes}

        return self._write(request_id=request_id, action="delivery_driver_edit", target_type="delivery_driver",
                           target_id=driver, payload=payload, actor=actor, work=work)
