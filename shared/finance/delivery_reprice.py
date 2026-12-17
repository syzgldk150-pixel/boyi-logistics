"""按已保存规则预览、核对并更新尚未付款的派送费。"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import hashlib
import json
from typing import Mapping

from shared.finance.db import fetchall, json_text
from shared.finance.delivery_bills import delivery_fee, parse_driver_id, select_delivery_rule
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError


class DeliveryRepriceMixin:
    def preview_delivery_reprice(self, payload):
        driver = _parse_scope(payload, apply=False)
        return self._read(lambda cursor: _plan(cursor, driver, lock=False)[0])

    def reprice_delivery_fees(self, payload, *, request_id, actor):
        driver = _parse_scope(payload, apply=True)

        def work(cursor):
            result, updates = _plan(cursor, driver, lock=True)
            if result["preview_hash"] != payload["preview_hash"]:
                raise FinanceError("DELIVERY_REPRICE_CHANGED", "规则、运单或付款状态已变化，未重算，请重新预览。")
            _apply(cursor, result, updates, actor)
            return result

        return self._write(request_id=request_id, action="delivery_reprice", target_type="delivery_driver",
                           target_id=driver or "all", payload=payload, actor=actor, work=work)


def _parse_scope(payload, *, apply):
    fields = {"driver_id", "confirmed", "preview_hash"} if apply else {"driver_id"}
    if not isinstance(payload, Mapping) or set(payload) != fields:
        raise FinanceValidationError("请指定重算范围，先预览再确认。")
    if apply and (payload["confirmed"] is not True or not isinstance(payload["preview_hash"], str)):
        raise FinanceValidationError("请核对差额并确认重算。")
    return parse_driver_id(payload["driver_id"], allow_none=True)


def _read_scope(cursor, driver, *, lock):
    args = () if driver is None else (driver,)
    where = "" if driver is None else " WHERE driver_id=%s"
    suffix = " FOR UPDATE" if lock else ""
    cursor.execute("SELECT id,name FROM finance_delivery_drivers" + (" WHERE id=%s" if driver else "")
                   + " ORDER BY id" + (" FOR SHARE" if lock else ""), args)
    names = {r["id"]: r["name"] for r in fetchall(cursor)}
    if driver is not None and driver not in names:
        raise FinanceNotFoundError("没有找到这位司机。")
    cursor.execute("SELECT id,driver_id,status,effective_from,revision,content_json FROM finance_delivery_fee_rules"
                   " WHERE status='active'" + (" AND (driver_id=%s OR driver_id IS NULL)" if driver else "")
                   + " ORDER BY id" + (" FOR SHARE" if lock else ""), args)
    rules = fetchall(cursor)
    for rule in rules:
        raw = rule.pop("content_json")
        rule["content"] = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    # 付款、生成凭证和退回都先核对同一张单头。锁定后重新读取凭证占用，不能沿用预览时的判断。
    cursor.execute("SELECT id,driver_id,status,revision,item_count,delivery_total,value_added_total,extra_fee_total,"
                   " payable_total,paid_at FROM finance_delivery_driver_settlements" + where
                   + (" AND" if driver else " WHERE") + " status<>'void' ORDER BY id" + suffix, args)
    headers = {r["id"]: r for r in fetchall(cursor)}
    posted = set()
    unsettled = [key for key, h in headers.items() if h["status"] == "settled"]
    for offset in range(0, len(unsettled), 500):
        chunk = unsettled[offset:offset + 500]
        marks = ",".join(["%s"] * len(chunk))
        cursor.execute("SELECT active_id FROM finance_voucher_sources WHERE kind='delivery'"
                       f" AND active_id IN ({marks})" + suffix, tuple(chunk))
        posted.update(r["active_id"] for r in fetchall(cursor))
    cursor.execute("SELECT id,name,driver_id,revision FROM finance_delivery_drafts" + where + " ORDER BY id" + suffix, args)
    drafts = {r["id"]: r for r in fetchall(cursor)}
    cursor.execute("SELECT i.tracking_number,i.arrival_date,i.date_source,i.driver_id,i.revision,i.entry_source,i.driver_edited,"
                   " JSON_UNQUOTE(JSON_EXTRACT(i.manual_json,'$.driver_fee_manual')) AS fee_manual,"
                   " i.settlement_id,i.delivery_fee,i.settlement_weight,i.delivery_rule_id,i.payable_total,"
                   " i.value_added_total,i.extra_fee,m.draft_id FROM finance_delivery_bill_items i"
                   " LEFT JOIN finance_delivery_draft_items m ON m.tracking_number=i.tracking_number"
                   " WHERE i.status='confirmed'" + (" AND i.driver_id=%s" if driver else "")
                   + " ORDER BY i.tracking_number" + suffix, args)
    return names, rules, headers, posted, drafts, fetchall(cursor)


def _skip(row, headers, posted):
    key = row["settlement_id"]
    if key is not None:
        head = headers.get(key)
        if not head or head["driver_id"] != row["driver_id"] or row["draft_id"] is not None:
            raise FinanceError("DELIVERY_SETTLEMENT_MISMATCH", "结算单和运单归属不符，请核对。")
        if head["status"] != "settled" or head["paid_at"] is not None:
            return f"结算单 #{key} 已付款"
        if key in posted:
            return f"结算单 #{key} 已关联有效凭证"
    if row["entry_source"] == "manual":
        return "保留手工补录"
    if row["driver_edited"] and row["fee_manual"] != "0":
        # 历史手改记录没有逐列标记，不能证明派费未经手填，保留原值。
        return "保留手填派费" if row["fee_manual"] == "1" else "历史手改记录，保留原派费"
    if row["delivery_fee"] is None:
        return "原单不计派送费"
    if row["settlement_weight"] is None:
        return "缺少结算重量"
    return None


def _plan(cursor, driver, *, lock):
    names, rules, headers, posted, drafts, items = _read_scope(cursor, driver, lock=lock)
    changes, excluded, updates = [], [], []
    diffs = defaultdict(Decimal)
    before = fee_before = delta = Decimal(0)
    groups = defaultdict(dict)
    for row in items:
        code, key, draft = row["tracking_number"], row["settlement_id"], row["draft_id"]
        owner = row["driver_id"]
        if (owner is not None and owner not in names) or (
                draft is not None and (draft not in drafts or drafts[draft]["driver_id"] != owner)):
            raise FinanceError("DELIVERY_DRAFT_CHANGED", "司机或草稿归属不一致，请刷新。")
        if key is not None:
            groups[key][code] = row
        reason = _skip(row, headers, posted)
        if not reason:
            rule = select_delivery_rule(rules, row["arrival_date"], owner)
            if rule is None:
                reason = "计费日期没有适用的派送费规则"
        if reason:
            excluded.append({"tracking_number": code, "reason": reason})
            continue
        old = row["delivery_fee"]
        if old + row["value_added_total"] + row["extra_fee"] != row["payable_total"]:
            raise FinanceError("DELIVERY_SETTLEMENT_MISMATCH", f"{code} 原应付与明细不符，请核对。")
        before += row["payable_total"]
        fee_before += old
        fee, steps = delivery_fee(rule, row["settlement_weight"])
        if fee == old and row["delivery_rule_id"] == rule["id"]:
            continue
        diff = fee - old
        delta += diff
        if key is not None:
            diffs[key] += diff
        group = f"结算单 #{key}" if key else (drafts[draft]["name"] if draft else "未分组")
        rule_name = ("司机" if rule["driver_id"] else "默认") + f" {rule['effective_from']}"
        changes.append({"tracking_number": code, "driver_name": names.get(owner, "未分配"),
                        "arrival_date": str(row["arrival_date"]), "date_source": row["date_source"], "group": group, "rule": rule_name,
                        "old_rule_id": row["delivery_rule_id"], "rule_id": rule["id"],
                        "before": str(old), "after": str(fee), "settlement_id": key, "draft_id": draft})
        updates.append((row, fee, row["payable_total"] + diff, rule["id"], [f"按{rule_name}起执行的派送费规则重算。", *steps]))
    settlements = []
    for key, diff in sorted(diffs.items()):
        head = headers[key]
        _check_lines(cursor, head, groups[key], lock=lock)
        settlements.append({"id": key, "revision": head["revision"], "before": str(head["payable_total"]),
                            "after": str(head["payable_total"] + diff), "delivery_total": str(head["delivery_total"] + diff)})
    result = {"driver_id": driver, "driver_name": names.get(driver), "total": len(items), "updated": len(changes),
              "unchanged": len(items) - len(changes) - len(excluded), "excluded": excluded, "changes": changes,
              "settlements": settlements, "before": str(before), "after": str(before + delta), "delta": str(delta),
              "fee_before": str(fee_before), "fee_after": str(fee_before + delta)}
    snapshot = [result, items, rules, drafts, headers, sorted(posted)]
    result["preview_hash"] = hashlib.sha256(json_text(snapshot).encode()).hexdigest()
    return result, updates

def _check_lines(cursor, head, items, *, lock):
    cursor.execute("SELECT tracking_number,arrival_date,date_source,settlement_weight,delivery_fee,value_added_total,extra_fee,"
                   " payable_total FROM finance_delivery_driver_settlement_lines WHERE settlement_id=%s"
                   " ORDER BY tracking_number" + (" FOR UPDATE" if lock else ""), (head["id"],))
    lines = fetchall(cursor)
    keys = {line["tracking_number"] for line in lines}
    if (keys != set(items) or len(lines) != head["item_count"]
            or any(any(items[line["tracking_number"]][k] != v for k, v in line.items()) for line in lines)
            or any((line["delivery_fee"] or 0) + line["value_added_total"] + line["extra_fee"] != line["payable_total"]
                   for line in lines)
            or any(sum(line[field] or 0 for line in lines) != head[total] for field, total in (
                ("delivery_fee", "delivery_total"), ("value_added_total", "value_added_total"),
                ("extra_fee", "extra_fee_total"), ("payable_total", "payable_total")))):
        raise FinanceError("DELIVERY_SETTLEMENT_MISMATCH", f"结算单 #{head['id']} 与运单明细不符，不能重算。")


def _apply(cursor, result, updates, actor):
    if not updates:
        raise FinanceValidationError("没有需要更新的派费。")
    drafts = set()
    for row, fee, payable, rule_id, steps in updates:
        code = row["tracking_number"]
        cursor.execute("UPDATE finance_delivery_bill_items SET delivery_fee=%s,payable_total=%s,delivery_rule_id=%s,"
                       " delivery_steps_json=%s,fees_updated_by=%s,fees_updated_at=NOW(6),revision=revision+1"
                       " WHERE tracking_number=%s AND revision=%s AND status='confirmed' AND entry_source='ronghui'",
                       (fee, payable, rule_id, json_text(steps), actor.label, code, row["revision"]))
        if cursor.rowcount != 1:
            raise FinanceError("DELIVERY_REPRICE_CHANGED", "运单发生变化，请重新预览。")
        if row["settlement_id"] is not None and row["delivery_fee"] != fee:
            cursor.execute("UPDATE finance_delivery_driver_settlement_lines SET delivery_fee=%s,payable_total=%s"
                           " WHERE settlement_id=%s AND tracking_number=%s", (fee, payable, row["settlement_id"], code))
            if cursor.rowcount != 1:
                raise FinanceError("DELIVERY_SETTLEMENT_CHANGED", "结算单明细发生变化，请重新预览。")
        if row["draft_id"]:
            drafts.add(row["draft_id"])
    for draft in sorted(drafts):
        cursor.execute("UPDATE finance_delivery_drafts SET revision=revision+1,updated_by=%s WHERE id=%s",
                       (actor.label, draft))
        if cursor.rowcount != 1:
            raise FinanceError("DELIVERY_DRAFT_CHANGED", "草稿发生变化，请重新预览。")
    for group in result["settlements"]:
        cursor.execute("UPDATE finance_delivery_driver_settlements SET delivery_total=%s,payable_total=%s,"
                       " revision=revision+1 WHERE id=%s AND status='settled' AND paid_at IS NULL AND revision=%s",
                       (group["delivery_total"], group["after"], group["id"], group["revision"]))
        if cursor.rowcount != 1:
            raise FinanceError("DELIVERY_SETTLEMENT_CHANGED", "付款状态发生变化，请重新预览。")
        cursor.execute("SELECT id,item_count,delivery_total,value_added_total,extra_fee_total,payable_total"
                       " FROM finance_delivery_driver_settlements WHERE id=%s", (group["id"],))
        header = fetchall(cursor)[0]
        cursor.execute("SELECT tracking_number,arrival_date,date_source,settlement_weight,delivery_fee,value_added_total,"
                       " extra_fee,payable_total FROM finance_delivery_bill_items WHERE settlement_id=%s", (group["id"],))
        _check_lines(cursor, header, {r["tracking_number"]: r for r in fetchall(cursor)}, lock=False)
