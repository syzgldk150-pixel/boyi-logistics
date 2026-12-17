"""办公室处理费用申请。申报只作人工登记，实结只读，锁单后的补差独立付款。"""

from __future__ import annotations

import base64
import datetime as dt
import json
from collections import defaultdict
from decimal import Decimal

from shared.driver_dispatch import ZONE, DriverError, digest
from shared.driver_monthly import driver_month
from shared.finance.books import positive
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.delivery_bills import MAX_BATCH, _money, parse_day, select_delivery_rule, value_added_types_for
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.money import ZERO


def _require(value, message):
    if not value:
        raise FinanceValidationError(message)


def _text(value, label, size=200):
    _require(isinstance(value, str) and 0 < len(value.strip()) <= size, f"请填写{label}，不超过 {size} 字。")
    return value.strip()


def _amount(value):
    result = _money(value, "金额")
    _require(result > 0, "金额必须大于零。")
    return result


def _loaded(value):
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def _allowed(cur, bill, repo):
    cur.execute("SELECT value_added_types_json FROM finance_delivery_bill_settings WHERE id=1 FOR SHARE")
    default = fetchone(cur)
    _require(default, "尚未配置增值费类型。")
    settings = {"value_added_types": _loaded(default["value_added_types_json"])}
    if bill["entry_source"] == "manual" or bill["driver_edited"] or not bill["arrival_date"]:
        return []
    rule_id = repo._applicable_rule(cur, bill["arrival_date"], bill["driver_id"])
    if not rule_id:
        return []
    cur.execute("SELECT value_added_json FROM finance_delivery_fee_rules WHERE id=%s FOR SHARE", (rule_id,))
    rule = {"value_added": _loaded(fetchone(cur)["value_added_json"])}
    return value_added_types_for(rule, settings)


_BILL_SELECT = """SELECT i.tracking_number,i.driver_id,i.arrival_date,i.entry_source,i.driver_edited,i.status,
        i.settlement_id,i.ronghui_detail_json,i.value_added_total,i.extra_fee,i.extra_fee_reason,i.revision,
        s.status settlement_status,l.value_added_total frozen_value,l.extra_fee frozen_extra,
        l.extra_fee_reason frozen_extra_reason
        FROM finance_delivery_bill_items i
        LEFT JOIN finance_delivery_driver_settlements s ON i.settlement_id=s.id AND s.driver_id=i.driver_id
        LEFT JOIN finance_delivery_driver_settlement_lines l ON s.id=l.settlement_id AND l.tracking_number=i.tracking_number"""


def _lock_bill(cur, claim):
    cur.execute(_BILL_SELECT + " WHERE i.tracking_number=%s FOR UPDATE", (claim["tracking_number"],))
    return _verified_bill(claim, fetchone(cur))


def _verified_bill(claim, bill):
    _require(bill and bill["driver_id"] == claim["driver_id"], "请先在派件账单核对单号，并分配给申请司机。")
    if bill["settlement_id"]:
        _require(
            bill["status"] == "confirmed"
            and bill["settlement_status"] in ("settled", "paid")
            and bill["frozen_value"] == bill["value_added_total"]
            and bill["frozen_extra"] == bill["extra_fee"],
            "原结算单归属或金额不一致，请核实。",
        )
    return bill


def platform_delta(claim, bill, entries, prior, allowed):
    """服务端重算本次可补金额。原账单按类型留存的快照须能反算司机增值费总额。"""
    kind = claim["balance_type"]
    actual = sum((r["amount"] for r in entries), ZERO)
    result = {
        "actual": actual,
        "short": max(ZERO, claim["declared_amount"] - actual),
        "prior": prior,
        "entries": entries,
        "delta": None,
    }
    if not entries:
        return {**result, "actual": None, "short": None, "issue": "尚无匹配实结，请先更新融辉实结明细。"}
    if any(not row["included"] for row in entries):
        return {**result, "issue": "存在未纳入收入的实结，请核对费用口径。"}
    if bill["entry_source"] == "manual" or bill["driver_edited"]:
        return {**result, "issue": "司机金额已由人工核定，实结仅供核对。"}
    if kind not in allowed:
        return {**result, "issue": "本票适用的派费规则未覆盖此费用，请人工核对。"}
    if not bill["settlement_id"]:
        return {**result, "issue": "尚未出结算单，请在派件账单刷新金额并核对。", "refresh": True}
    details = _loaded(bill["ronghui_detail_json"])
    if not isinstance(details, list):
        return {**result, "issue": "原单缺少分项快照，请人工核对。"}
    counted = [r for r in details if r.get("part") == "value_added" and r.get("counted")]
    if sum((Decimal(r["amount"]) for r in counted), ZERO) != bill["frozen_value"]:
        return {**result, "issue": "原单增值费与分项合计不符，请人工核对。"}
    baseline = sum((Decimal(r["amount"]) for r in counted if r["type"] == kind), ZERO)
    delta = actual - baseline - prior
    return {
        **result,
        "baseline": baseline,
        "delta": max(ZERO, delta),
        "issue": "实结低于已计金额，请人工核对。" if delta < 0 else ("已全部计入司机应付。" if not delta else ""),
    }


def _match(cur, claim, bill, repo):
    no = claim["tracking_number"]
    cur.execute("SELECT issue,checked_at FROM finance_delivery_income_checks WHERE tracking_number=%s FOR SHARE", (no,))
    checked = fetchone(cur)
    if not checked or checked["issue"]:
        return {"issue": checked["issue"] if checked else "尚未核对融辉结算明细。"}
    cur.execute(
        """SELECT id,balance_order,balance_date,amount,included FROM finance_delivery_income
        WHERE tracking_number=%s AND balance_type=%s ORDER BY id FOR SHARE""",
        (no, claim["balance_type"]),
    )
    entries = fetchall(cur)
    cur.execute("SELECT amount FROM finance_driver_adjustments WHERE claim_id=%s FOR SHARE", (claim["id"],))
    prior = sum((r["amount"] for r in fetchall(cur)), ZERO)
    return _matched(claim, bill, entries, prior, _allowed(cur, bill, repo), checked)


def _matched(claim, bill, entries, prior, allowed, checked):
    match = platform_delta(claim, bill, entries, prior, allowed)
    match["checked_at"] = checked["checked_at"]
    match["basis"] = digest(json_text([bill["settlement_id"], bill["revision"], match]))
    return match


def _driver_progress(claim, bill, adjustments):
    """逐项核对已记入原单的金额和补差。原单已付款本身不是此项已付款的依据。"""
    if any(
        row["driver_id"] != claim["driver_id"]
        or row["tracking_number"] != claim["tracking_number"]
        or row["source_settlement_id"] != bill["settlement_id"]
        for row in adjustments
    ):
        return "司机费用待核"
    if claim["kind"] == "platform":
        match = claim["match"]
        if match.get("refresh"):
            return "待刷新派费"
        if match.get("delta") is None:
            return "司机费用待核" if match.get("actual") is not None else ""
        if match["delta"] > ZERO:
            return "待补差"
        target, baseline = match["actual"], match["baseline"]
    else:
        target = claim["approved_amount"]
        reason = bill["frozen_extra_reason"] if bill["settlement_id"] else bill["extra_fee_reason"]
        baseline = bill["extra_fee"] if (reason or "").startswith(f"申请 #{claim['id']} ") else ZERO
    if (
        not target
        or target < ZERO
        or baseline < ZERO
        or baseline + sum((r["amount"] for r in adjustments), ZERO) != target
    ):
        return "司机费用待核"
    states = {r["status"] for r in adjustments}
    if baseline:
        states.add(bill["settlement_status"] if bill["settlement_id"] else bill["status"])
    if states == {"paid"}:
        return "已结给司机"
    if "open" in states:
        return "待确认"
    if "confirmed" in states:
        return "待结算"
    return "已结算待付款" if "settled" in states else "司机费用待核"


def _list_matches(cur, claims, adjustments):
    """按票号分批读取实结与原账单，预览不加行锁。核准时在写事务中重新加锁校验。"""
    cur.execute("SELECT value_added_types_json FROM finance_delivery_bill_settings WHERE id=1")
    default = fetchone(cur)
    _require(default, "尚未配置增值费类型。")
    settings = {"value_added_types": _loaded(default["value_added_types_json"])}
    types = set(settings["value_added_types"])
    cur.execute("""SELECT driver_id,effective_from,status,value_added_json FROM finance_delivery_fee_rules
                   WHERE status='active' ORDER BY effective_from DESC,id DESC""")
    rules = fetchall(cur)
    for rule in rules:
        rule["value_added"] = _loaded(rule.pop("value_added_json"))
        types.update(fee["ronghui_type"] for fee in rule["value_added"] or [])
    by_code, by_claim = defaultdict(list), defaultdict(list)
    for claim in claims:
        if claim["status"] in ("declared", "credited"):
            by_code[claim["tracking_number"]].append(claim)
    for row in adjustments:
        by_claim[row["claim_id"]].append(row)
    numbers = list(by_code)
    for i in range(0, len(numbers), MAX_BATCH):
        batch = tuple(numbers[i : i + MAX_BATCH])
        marks = ",".join(["%s"] * len(batch))
        cur.execute(_BILL_SELECT + f" WHERE i.tracking_number IN ({marks})", batch)
        bills = {r["tracking_number"]: r for r in fetchall(cur)}
        cur.execute(
            f"""SELECT tracking_number,issue,checked_at FROM finance_delivery_income_checks
                        WHERE tracking_number IN ({marks})""",
            batch,
        )
        checks = {r["tracking_number"]: r for r in fetchall(cur)}
        cur.execute(
            f"""SELECT tracking_number,balance_type,id,balance_order,balance_date,amount,included
                        FROM finance_delivery_income WHERE tracking_number IN ({marks}) ORDER BY id""",
            batch,
        )
        income = defaultdict(list)
        for row in fetchall(cur):
            income[row.pop("tracking_number"), row.pop("balance_type")].append(row)
        for no in batch:
            bill = bills.get(no)
            checked = checks.get(no)
            rule = (
                select_delivery_rule(rules, bill["arrival_date"], bill["driver_id"])
                if bill and bill["arrival_date"] and bill["entry_source"] != "manual" and not bill["driver_edited"]
                else None
            )
            allowed = value_added_types_for(rule, settings) if rule else []
            for claim in by_code[no]:
                linked = by_claim[claim["id"]]
                try:
                    _verified_bill(claim, bill)
                    if claim["status"] == "declared":
                        if not checked or checked["issue"]:
                            claim["match"] = {"issue": checked["issue"] if checked else "尚未核对融辉结算明细。"}
                            claim["platform_progress"] = "实结待核" if checked else "已申报待核实"
                            continue
                        entries = income[no, claim["balance_type"]]
                        prior = sum((r["amount"] for r in linked), ZERO)
                        match = _matched(claim, bill, entries, prior, allowed, checked)
                        claim["match"] = match
                        claim["platform_progress"] = (
                            "已申报待到账" if not entries else "少结" if match["short"] > ZERO else "已到账"
                        )
                    claim["driver_progress"] = _driver_progress(claim, bill, linked)
                except FinanceValidationError as exc:
                    claim["match"] = {"issue": exc.message}
                    claim["driver_progress"] = "司机费用待核"
    return sorted(types)


def _list(cur, body):

    did = positive(body["driver_id"]) if body.get("driver_id") else None
    no = _text(body["tracking_number"], "单号", 64).upper() if body.get("tracking_number") else None
    cur.execute("SELECT id,name FROM finance_delivery_drivers ORDER BY name,id")
    drivers = fetchall(cur)
    where, args = [], []
    if did:
        where.append("driver_id=%s")
        args.append(did)
    if no:
        where.append("tracking_number=%s")
        args.append(no)
    filter_sql = " WHERE " + " AND ".join(where) if where else ""
    cur.execute(
        """SELECT id,driver_id,tracking_number,kind,fee_name,amount,reason,status,review_note,reviewed_by,
        approved_amount,balance_type,declared_amount,declaration_date,created_at,revision,photo_digest IS NOT NULL has_photo
        FROM finance_driver_claims"""
        + filter_sql
        + " ORDER BY id DESC",
        tuple(args),
    )
    claims = fetchall(cur)
    cur.execute(
        """SELECT id,claim_id,source_settlement_id,driver_id,tracking_number,fee_name,business_date,
        amount,status,payment_date,revision FROM finance_driver_adjustments"""
        + filter_sql
        + " ORDER BY id DESC",
        tuple(args),
    )
    adjustments = fetchall(cur)
    cur.execute(
        """SELECT id,driver_id,month_start,status,reason,reply,created_at FROM finance_driver_reconciliations"""
        + (" WHERE driver_id=%s" if did else "")
        + " ORDER BY id DESC",
        (did,) if did else (),
    )
    responses = fetchall(cur)
    types = _list_matches(cur, claims, adjustments)
    return json.loads(
        json_text(
            {
                "claims": claims,
                "adjustments": adjustments,
                "responses": responses,
                "drivers": drivers,
                "types": types,
            }
        )
    )


def _credit(cur, claim, bill, amount, actor, basis):
    no = claim["tracking_number"]
    if bill["settlement_id"]:
        cur.execute(
            """INSERT INTO finance_driver_adjustments
            (claim_id,source_settlement_id,driver_id,tracking_number,fee_name,business_date,amount,basis_json,created_by)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                claim["id"],
                bill["settlement_id"],
                claim["driver_id"],
                no,
                claim["fee_name"],
                dt.datetime.now(ZONE).date(),
                amount,
                json_text(basis),
                actor.label,
            ),
        )
        return {"adjustment_id": cur.lastrowid, "amount": format(amount, "f")}
    _require(
        claim["kind"] == "other" and bill["status"] == "open",
        "此单已确认，请先按原流程撤销确认，或出结算单后单独补差。",
    )
    reason = f"申请 #{claim['id']} {claim['fee_name']} · {basis['note']}"
    _require(len(reason) <= 200, "核准说明过长，请缩短后重试。")
    cur.execute(
        """UPDATE finance_delivery_bill_items SET extra_fee=%s,extra_fee_reason=%s,extra_fee_by=%s,
        extra_fee_at=CURRENT_TIMESTAMP(6),revision=revision+1 WHERE tracking_number=%s AND revision=%s
        AND settlement_id IS NULL AND status='open' AND extra_fee=0""",
        (amount, reason, actor.label, no, bill["revision"]),
    )
    _require(cur.rowcount == 1, "原单已变化，请重新查询。")
    return {"amount": format(amount, "f"), "on_bill": True}


def _write(cur, repo, action, key, body, actor):
    if action == "resolve":
        note = _text(body.get("note"), "处理回复")
        cur.execute(
            """UPDATE finance_driver_reconciliations SET status='resolved',reply=%s,resolved_by=%s,
            resolved_at=CURRENT_TIMESTAMP(6) WHERE id=%s AND status='disputed'""",
            (note, actor.label, key),
        )
        _require(cur.rowcount == 1, "异议已处理或不存在，请刷新。")
        return {"id": key, "reply": note}
    revision = positive(body.get("revision"))
    if action == "settle":
        cur.execute(
            """UPDATE finance_driver_adjustments SET status='settled',settled_by=%s,
            settled_at=CURRENT_TIMESTAMP(6),revision=revision+1 WHERE id=%s AND status='confirmed' AND revision=%s""",
            (actor.label, key, revision),
        )
        _require(cur.rowcount == 1, "补差单状态已变化，请刷新。")
        return {"id": key, "status": "settled"}
    cur.execute(
        """SELECT id,driver_id,tracking_number,fee_name,kind,status,revision,balance_type,declared_amount
        FROM finance_driver_claims WHERE id=%s FOR UPDATE""",
        (key,),
    )
    claim = fetchone(cur)
    _require(claim and claim["revision"] == revision, "申请已变化，请刷新。")
    result = {"id": key, "tracking_number": claim["tracking_number"], "driver_id": claim["driver_id"]}
    if action in ("approve", "reject"):
        _require(
            claim["status"] == "pending" or (action == "reject" and claim["status"] == "approved"), "申请当前不能审核。"
        )
        note = _text(body.get("note"), "审核说明")
        status, amount = "rejected", None
        if action == "approve":
            bill = _lock_bill(cur, claim)
            status = "approved"
            if claim["kind"] == "other":
                _require(
                    bill["extra_fee"] == ZERO and body.get("checked") is True,
                    "请核对原单其他增值费，已计入的费用不能重复核准。",
                )
                amount = _amount(body.get("amount"))
                result.update(_credit(cur, claim, bill, amount, actor, {"note": note}))
                status = "credited"
        cur.execute(
            """UPDATE finance_driver_claims SET status=%s,review_note=%s,reviewed_at=CURRENT_TIMESTAMP(6),
            reviewed_by=%s,approved_amount=%s,revision=revision+1 WHERE id=%s""",
            (status, note, actor.label, amount, key),
        )
        return {**result, "status": status, "note": note}
    _require(claim["kind"] == "platform", "该申请不属于平台费用。")
    bill = _lock_bill(cur, claim)
    if action == "declare":
        _require(claim["status"] == "approved", "请先审核申请，已登记的费用不能重复登记。")
        kind = _text(body.get("balance_type"), "对应的融辉结算类型", 60)
        _require(not kind.startswith("付派送费") and kind != "派到付款", "请选择增值费类型。")
        date = parse_day(body.get("date"), "申报日期")
        _require(1000 <= date.year and date <= dt.datetime.now(ZONE).date(), "请核对实际申报日期。")
        amount = _amount(body.get("amount"))
        cur.execute(
            """SELECT id FROM finance_driver_claims WHERE tracking_number=%s AND balance_type=%s
            AND active_claim=1 FOR UPDATE""",
            (claim["tracking_number"], kind),
        )
        _require(not fetchone(cur), "同一单号、结算类型已登记，请核对已有申报，避免重复计费。")
        cur.execute(
            """UPDATE finance_driver_claims SET status='declared',balance_type=%s,declared_amount=%s,
            declaration_date=%s,declared_at=CURRENT_TIMESTAMP(6),declared_by=%s,revision=revision+1 WHERE id=%s""",
            (kind, amount, date, actor.label, key),
        )
        return {**result, "status": "declared", "date": str(date), "balance_type": kind, "amount": format(amount, "f")}
    _require(action == "adjust" and claim["status"] == "declared", "此申请尚未申报。")
    match = _match(cur, claim, bill, repo)
    _require(match.get("basis") and match["basis"] == body.get("basis"), "结算或规则已变化，请重新核对差额。")
    _require(bill["settlement_id"] and (match.get("delta") or ZERO) > 0, "没有可补的司机差额。")
    result.update(_credit(cur, claim, bill, match["delta"], actor, match))
    cur.execute("UPDATE finance_driver_claims SET revision=revision+1 WHERE id=%s", (key,))
    return result


def office(repo, body, actor, request_id):
    action = body.get("action")
    if action == "photo":

        def read_photo(cur):
            cur.execute("SELECT photo,photo_digest FROM finance_driver_claims WHERE id=%s", (positive(body.get("id")),))
            row = fetchone(cur)
            _require(row and row["photo"] and digest(row["photo"]) == row["photo_digest"], "未找到可核验的现场照片。")
            return {"photo": base64.b64encode(row["photo"]).decode("ascii")}

        return repo._read(read_photo)
    if action == "list":
        return repo._read(lambda cur: _list(cur, body))
    if action == "month":
        if not actor.is_super_admin:
            raise FinanceError("DRIVER_MONTH_FORBIDDEN", "仅超级管理员可以查阅跨账套司机月账。", http_status=403)
        did = positive(body.get("driver_id"))
        try:
            with repo._transaction(global_access=True) as cur:
                cur.execute("SELECT id FROM finance_delivery_drivers WHERE id=%s", (did,))
                _require(fetchone(cur), "未找到这位司机。")
                return driver_month(cur, did, body.get("month"))
        except DriverError as exc:
            raise FinanceValidationError(str(exc)) from exc
    _require(action in ("approve", "reject", "declare", "adjust", "settle", "resolve"), "处理动作无效。")
    key = positive(body.get("id"))
    target = {"settle": "driver_adjustment", "resolve": "driver_reconciliation"}.get(action, "driver_claim")
    return repo._write(
        request_id=request_id,
        action="driver_claim_" + action,
        target_type=target,
        target_id=key,
        payload=body,
        actor=actor,
        work=lambda cur: _write(cur, repo, action, key, body, actor),
    )
