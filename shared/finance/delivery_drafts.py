"""司机结算草稿只保存分组。原单始终是确认金额、版本和司机归属的唯一来源。"""
from __future__ import annotations

from typing import Any, Mapping

from shared.finance.db import fetchall, fetchone
from shared.finance.delivery_bills import MAX_SETTLEMENT_ITEMS, parse_driver_id, parse_extra_fee
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import FinanceActor, expected_revision


def draft_number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 10**18:
        raise FinanceValidationError("请选择有效的结算草稿。")
    return value


def settlement_items(items: Any) -> dict[str, int]:
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_SETTLEMENT_ITEMS:
        raise FinanceValidationError(f"请选择运单（一次最多 {MAX_SETTLEMENT_ITEMS} 单）。")
    wanted: dict[str, int] = {}
    for item in items:
        if not isinstance(item, Mapping) or set(item) != {"tracking_number", "revision"}:
            raise FinanceValidationError("结算内容无效。")
        code = str(item["tracking_number"] or "").strip().upper()
        if not code or len(code) > 64 or not code.replace("-", "").isalnum() or code in wanted:
            raise FinanceValidationError("结算单里的单号无效或重复。")
        wanted[code] = expected_revision(item["revision"])
    return wanted


def check_claimed_fees(cursor, driver_id, fees):
    """在原单锁内核对已申报的司机归属和直接记入原单的核准费用。独立补差不占用原单金额。"""
    codes = sorted(fees)
    for start in range(0, len(codes), 500):
        batch = codes[start:start + 500]
        marks = ",".join(["%s"] * len(batch))
        cursor.execute(
            "SELECT c.id,c.tracking_number,c.driver_id,c.kind,c.approved_amount,c.fee_name,c.review_note"
            f" FROM finance_driver_claims c WHERE c.tracking_number IN ({marks})"
            " AND ((c.kind='platform' AND c.status='declared') OR (c.kind='other' AND c.status='credited'"
            " AND NOT EXISTS(SELECT 1 FROM finance_driver_adjustments a WHERE a.claim_id=c.id)))",
            tuple(batch),
        )
        for claim in fetchall(cursor):
            code = claim["tracking_number"]
            if claim["kind"] == "platform":
                if claim["driver_id"] != driver_id:
                    raise FinanceError(
                        "DELIVERY_CLAIM_LOCKED",
                        f"{code} 的增值费申请 #{claim['id']} 已登记平台申报，请保留原申请司机以便核对实结和补差。",
                    )
                continue
            reason = f"申请 #{claim['id']} {claim['fee_name']} · {claim['review_note']}"
            if claim["driver_id"] != driver_id or fees.get(code) != (claim["approved_amount"], reason):
                raise FinanceError(
                    "DELIVERY_CLAIM_LOCKED",
                    f"{code} 已核准其他增值费申请 #{claim['id']}，请保留申请司机、核准金额和原说明。",
                )


def lock_draft(cursor, driver_id, draft_id, revision):
    cursor.execute("SELECT id, name, revision, source_settlement_id FROM finance_delivery_drafts WHERE id=%s AND driver_id=%s FOR UPDATE",
                   (draft_id, driver_id))
    draft = fetchone(cursor)
    if not draft or draft["revision"] != revision:
        raise FinanceError("DELIVERY_DRAFT_CHANGED", "这份草稿已变更或不属于这位司机，请刷新后核对。")
    cursor.execute("SELECT tracking_number FROM finance_delivery_draft_items WHERE draft_id=%s", (draft_id,))
    return draft, {r["tracking_number"] for r in fetchall(cursor)}


def draft_owners(cursor, codes):
    owners = {}
    for start in range(0, len(codes), 500):
        part = codes[start:start + 500]
        marks = ",".join(["%s"] * len(part))
        cursor.execute("SELECT m.tracking_number, d.id, d.name FROM finance_delivery_draft_items m"
                       f" JOIN finance_delivery_drafts d ON d.id=m.draft_id WHERE m.tracking_number IN ({marks})",
                       tuple(part))
        owners.update({row["tracking_number"]: row for row in fetchall(cursor)})
    return owners


def occupied(owner):
    return FinanceError("DELIVERY_DRAFT_OCCUPIED",
                        f"单号 {owner['tracking_number']} 已在草稿「{owner['name']}」中，请打开这份草稿或先移出该单。")


def draft_list(cursor, driver_id):
    cursor.execute("SELECT d.id, d.name, d.revision, d.source_settlement_id, COUNT(m.tracking_number) AS item_count"
                   " FROM finance_delivery_drafts d LEFT JOIN finance_delivery_draft_items m ON m.draft_id=d.id"
                   " WHERE d.driver_id=%s GROUP BY d.id,d.name,d.revision,d.source_settlement_id ORDER BY d.id DESC", (driver_id,))
    return fetchall(cursor)


def return_to_draft(cursor, settlement_id, row, actor):
    """调用者已锁定未付款结算单，退回与保留原结算单快照在同一事务内完成。"""
    if row["status"] != "settled":
        raise FinanceError("DELIVERY_SETTLEMENT_PAID", "只有未付款的有效结算单可以修改。")
    cursor.execute("SELECT 1 FROM finance_voucher_sources WHERE kind='delivery' AND active_id=%s FOR UPDATE",
                   (settlement_id,))
    if fetchone(cursor):
        raise FinanceError("DELIVERY_SETTLEMENT_POSTED", "这张结算单已关联有效财务凭证，请先由会计核对并处理原凭证。")
    driver = row["driver_id"]
    cursor.execute("SELECT tracking_number,payable_total FROM finance_delivery_driver_settlement_lines WHERE settlement_id=%s",
                   (settlement_id,))
    amounts = {line["tracking_number"]: line["payable_total"] for line in fetchall(cursor)}
    codes = set(amounts)
    cursor.execute("SELECT tracking_number,driver_id,status,payable_total FROM finance_delivery_bill_items"
                   " WHERE settlement_id=%s ORDER BY tracking_number FOR UPDATE", (settlement_id,))
    items = fetchall(cursor)
    if (len(items) != row["item_count"] or not items or {i["tracking_number"] for i in items} != codes
            or any(i["driver_id"] != driver or i["status"] != "confirmed"
                   or i["payable_total"] != amounts[i["tracking_number"]] for i in items)
            or sum(i["payable_total"] for i in items) != row["payable_total"]):
        raise FinanceError("DELIVERY_SETTLEMENT_MISMATCH", "原结算单与已确认运单不一致，未作修改。")
    name = f"修改 #{settlement_id}" + (f" · {row['note']}" if row.get("note") else "")
    name = name[:60]
    cursor.execute("SELECT id FROM finance_delivery_drafts WHERE driver_id=%s AND name=%s", (driver, name))
    if fetchone(cursor):
        raise FinanceError("DELIVERY_DRAFT_NAME_TAKEN", f"请先将同名草稿「{name}」重命名。")
    cursor.execute("INSERT INTO finance_delivery_drafts (driver_id,name,source_settlement_id,created_by,updated_by)"
                   " VALUES (%s,%s,%s,%s,%s)", (driver, name, settlement_id, actor.label, actor.label))
    draft_id = int(cursor.lastrowid)
    cursor.executemany("INSERT INTO finance_delivery_draft_items (draft_id,tracking_number) VALUES (%s,%s)",
                       [(draft_id, code) for code in sorted(codes)])
    _, saved = lock_draft(cursor, driver, draft_id, 1)
    if saved != codes:
        raise FinanceError("DELIVERY_DRAFT_MISMATCH", "草稿与原结算单运单不一致，已回滚。")
    return draft_id


class DeliveryDraftsMixin:
    def change_delivery_draft(self, payload: Mapping[str, Any], *, request_id: Any, actor: FinanceActor) -> dict:
        fields = {"create": {"name"}, "rename": {"name"}, "add": {"items"}, "remove": {"items"}, "delete": set(),
                  "extra": {"items", "amount", "reason"}}
        action = payload.get("action") if isinstance(payload, Mapping) else None
        if not isinstance(action, str) or action not in fields:
            raise FinanceValidationError("草稿操作无效。")
        allowed = {"action", "driver_id"} | fields[action]
        if action != "create":
            allowed.update({"draft_id", "expected_revision"})
        if action == "create" and "items" in payload:
            allowed.add("items")
        if set(payload) != allowed:
            raise FinanceValidationError("草稿内容不完整或含有未知字段。")
        driver = parse_driver_id(payload["driver_id"])
        draft_id = draft_number(payload["draft_id"]) if action != "create" else None
        revision = expected_revision(payload["expected_revision"]) if draft_id else None
        wanted = settlement_items(payload["items"]) if "items" in payload else {}
        if action == "extra":
            if len(wanted) != 1 or payload["amount"] is None or not str(payload["amount"]).strip():
                raise FinanceValidationError("请选择一单并填写其他增值费，清除时请填 0。")
            amount, reason = parse_extra_fee({"amount": payload["amount"], "reason": payload["reason"]})
        name = payload.get("name")
        if "name" in allowed:
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
                raise FinanceValidationError("请输入 1 至 60 个字符的草稿名称。")
            name = name.strip()

        def work(cursor):
            self._driver_row(cursor, driver, active=action in {"create", "add"})
            current_id = draft_id
            if draft_id:
                draft, members = lock_draft(cursor, driver, draft_id, revision)
                old_name = draft["name"]
            else:
                old_name, members = None, set()
            if name:
                cursor.execute("SELECT id FROM finance_delivery_drafts WHERE driver_id=%s AND name=%s", (driver, name))
                other = fetchone(cursor)
                if other and other["id"] != draft_id:
                    raise FinanceError("DELIVERY_DRAFT_NAME_TAKEN", "这位司机已有同名草稿，请换个名称。")
            if action == "delete":
                # 外键仅向下清理分组关系，不触碰原单。
                cursor.execute("DELETE FROM finance_delivery_drafts WHERE id=%s", (draft_id,))
                return {"id": draft_id, "name": old_name, "released": len(members)}
            if action == "create":
                cursor.execute("INSERT INTO finance_delivery_drafts (driver_id,name,created_by,updated_by)"
                               " VALUES (%s,%s,%s,%s)", (driver, name, actor.label, actor.label))
                current_id = int(cursor.lastrowid)
            codes = sorted(wanted)
            for start in range(0, len(codes), 500):
                part = codes[start:start + 500]
                marks = ",".join(["%s"] * len(part))
                cursor.execute("SELECT tracking_number,revision FROM finance_delivery_bill_items"
                               " WHERE driver_id=%s AND (status='confirmed' OR (entry_source='manual' AND %s))"
                               " AND settlement_id IS NULL"
                               f" AND tracking_number IN ({marks}) ORDER BY tracking_number FOR UPDATE", (driver, action != "extra", *part))
                actual = {r["tracking_number"]: r["revision"] for r in fetchall(cursor)}
                if any(actual.get(code) != wanted[code] for code in part):
                    raise FinanceError("DELIVERY_DRAFT_ITEMS_CHANGED", "运单归属、状态或金额已变更，请刷新后核对。")
                if action == "remove":
                    if not members.issuperset(part):
                        raise FinanceError("DELIVERY_DRAFT_CHANGED", "所选单不全在这份草稿中，请刷新后核对。")
                    cursor.execute(f"DELETE FROM finance_delivery_draft_items WHERE draft_id=%s AND tracking_number IN ({marks})",
                                   (current_id, *part))
                    members.difference_update(part)
            if action == "extra":
                code = codes[0]
                if code not in members:
                    raise FinanceError("DELIVERY_DRAFT_CHANGED", "该单不在草稿里，请刷新后核对。")
                check_claimed_fees(cursor, driver, {code: (amount, reason)})
                cursor.execute("UPDATE finance_delivery_bill_items SET payable_total=payable_total-extra_fee+%s,"
                               " extra_fee=%s,extra_fee_reason=%s,extra_fee_by=%s,extra_fee_at=CURRENT_TIMESTAMP(6),"
                               " revision=revision+1 WHERE tracking_number=%s", (amount, amount, reason, actor.label, code))
                cursor.execute("SELECT extra_fee,payable_total,delivery_fee,value_added_total FROM finance_delivery_bill_items"
                               " WHERE tracking_number=%s", (code,))
                row = fetchone(cursor)
                if (not row or row["extra_fee"] != amount or row["value_added_total"] is None
                        or row["payable_total"] != (row["delivery_fee"] or 0) + row["value_added_total"] + amount):
                    raise FinanceError("DELIVERY_DRAFT_MISMATCH", "其他增值费与应付合计不一致，已回滚。")
            elif codes and action != "remove":
                owners = draft_owners(cursor, codes)
                if owners:
                    raise occupied(next(iter(owners.values())))
                if len(members) + len(codes) > MAX_SETTLEMENT_ITEMS:
                    raise FinanceValidationError(f"每份草稿最多 {MAX_SETTLEMENT_ITEMS} 单，请分批保存。")
                cursor.executemany("INSERT INTO finance_delivery_draft_items (draft_id, tracking_number) VALUES (%s,%s)",
                                   [(current_id, code) for code in codes])
                members.update(codes)
            if draft_id:
                cursor.execute("UPDATE finance_delivery_drafts SET name=%s,revision=revision+1,updated_by=%s WHERE id=%s",
                               (name or old_name, actor.label, draft_id))
            cursor.execute("SELECT tracking_number FROM finance_delivery_draft_items WHERE draft_id=%s", (current_id,))
            if {r["tracking_number"] for r in fetchall(cursor)} != members:
                raise FinanceError("DELIVERY_DRAFT_MISMATCH", "草稿运单核对不一致，本次修改已回滚。")
            return {"id": current_id, "name": name or old_name, "item_count": len(members),
                    **({"tracking_number": codes[0], "extra_fee": str(amount)} if action == "extra" else {}),
                    "revision": (revision or 0) + 1, "driver_id": driver}

        return self._write(request_id=request_id, action="delivery_draft_" + action, target_type="delivery_draft",
                           target_id=draft_id or driver, payload=dict(payload), actor=actor, work=work)
