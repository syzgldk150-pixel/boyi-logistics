"""司机付款、业务凭证来源和后续核销。使用当前账套的事务和权限。"""

import datetime as dt
import json
from decimal import Decimal

from shared.finance.books import positive
from shared.finance.business import require
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError
from shared.finance.models import month_bounds, parse_amount, parse_date, parse_month

DRIVER_KINDS = {
    "delivery": "派件结算",
    "delivery_clear": "派费核销",
    "adjustment": "司机补差",
    "pickup": "接货付款",
    "pickup_cost": "接货转成本",
    "delivery_income": "派件收入",
}
PAYMENT_TABLES = {"delivery": "finance_delivery_driver_settlements", "adjustment": "finance_driver_adjustments"}


def reserve_payment(c, account_code, reference, kind, source_id, attachment=None):
    require(isinstance(reference, str) and 0 < len(reference.strip()) <= 128, "请填写付款流水号或现金凭单编号。")
    require(isinstance(account_code, str) and account_code, "请选择资金账户。")
    c.execute(
        "SELECT f.id FROM finance_fund_accounts f JOIN finance_accounts a ON f.account_code=a.code"
        " WHERE f.account_code=%s AND f.is_enabled=1 AND a.is_active=1 AND a.is_group=0 FOR UPDATE",
        (account_code,),
    )
    require(fetchone(c), "请选择当前公司已启用的资金账户。")
    c.execute(
        "SELECT id FROM finance_driver_payments WHERE account_code=%s AND reference=%s FOR UPDATE",
        (account_code, reference.strip()),
    )
    require(not fetchone(c), "此资金账户的付款流水已用于司机结算，请核对。")
    # 银行入账日可能晚于实付日。只比对该账套、同一资金户的同号等额支出。
    table = "finance_driver_pickup_settlements" if kind == "pickup" else PAYMENT_TABLES[kind]
    column = "amount" if kind == "adjustment" else "payable_total"
    c.execute(
        "SELECT r.id FROM finance_cash_registrations r JOIN finance_source_lines l ON l.id=r.statement_id"
        f" JOIN {table} t ON t.id=%s WHERE r.account_code=%s AND r.direction='out' AND r.returned=''"
        f" AND r.amount=t.{column} AND l.amount=-r.amount AND l.amount<0"
        " AND CAST(TRIM(l.reference) AS BINARY)=CAST(%s AS BINARY) LIMIT 1 FOR UPDATE",
        (source_id, account_code, reference.strip()),
    )
    require(not fetchone(c), "该银行支出已登记为出纳流水，请核对原登记及凭证，不能重复登记司机付款。")
    if kind == "delivery":
        c.execute(
            "SELECT s.book_id,s.amount,l.account_code,l.credit,a.account_type,t.payable_total"
            " FROM finance_voucher_sources s JOIN finance_delivery_driver_settlements t ON t.id=s.source_id"
            " LEFT JOIN finance_voucher_lines l ON l.voucher_id=s.voucher_id AND l.line_no=s.line_no+1"
            " LEFT JOIN finance_accounts a ON a.code=l.account_code"
            " WHERE s.kind='delivery' AND s.active_id=%s FOR UPDATE",
            (source_id,),
        )
        posted = fetchone(c)
        if posted:
            require(
                posted["book_id"] == c.book_id
                and posted["credit"] == posted["amount"] == posted["payable_total"]
                and posted["account_type"] in {"payable", "cash", "bank", "fund"},
                "原派件凭证的账套、金额或贷方科目异常，请先核对。",
            )
            require(
                posted["account_type"] == "payable" or posted["account_code"] == account_code,
                "原派件凭证已贷记其他资金账户，请核对原凭证与实际付款账户。",
            )
    if attachment:
        require(
            isinstance(attachment, str)
            and attachment.startswith(("data:image/jpeg;base64,", "data:image/png;base64,"))
            and len(attachment) < 400000,
            "请上传不超过 290 KB 的 JPG 或 PNG 凭据。",
        )
    c.execute(
        "INSERT INTO finance_driver_payments(kind,source_id,account_code,reference,attachment) VALUES(%s,%s,%s,%s,%s)",
        (kind, source_id, account_code, reference.strip(), attachment or None),
    )


def driver_visibility(book, kind, *, assigned=False):
    """Shared sources belong to the whole settlement, even before its cost voucher exists."""
    book = positive(book)
    if kind in ("delivery", "delivery_clear"):
        match = "bi.settlement_id=d.id"
    elif kind == "adjustment":
        match = "bi.settlement_id=d.source_settlement_id"
    else:
        match = "bi.settlement_id=i.settlement_id OR bi.tracking_number=i.tracking_number"

    def test(op):
        return (
            "EXISTS(SELECT 1 FROM finance_delivery_bill_items bi"
            " LEFT JOIN finance_delivery_driver_settlements bh ON bh.id=bi.settlement_id"
            " LEFT JOIN finance_voucher_sources bs ON bs.kind='delivery' AND bs.active_id=bi.settlement_id"
            f" WHERE ({match}) AND (bh.book_id{op}{book} OR bs.book_id{op}{book}"
            " OR EXISTS(SELECT 1 FROM finance_delivery_income bf WHERE bf.tracking_number=bi.tracking_number"
            f" AND bf.book_id{op}{book})"
            " OR EXISTS(SELECT 1 FROM finance_driver_adjustments ba WHERE ba.tracking_number=bi.tracking_number"
            f" AND ba.book_id{op}{book})))"
        )

    return " AND NOT " + test("<>") + (" AND " + test("=") if assigned else "")


def _scope(c, kind, key):
    """Lock the parent before the full ticket set, as in draft edit, void and repricing."""
    parent = key
    if kind != "delivery":
        table = "finance_driver_adjustments" if kind == "adjustment" else "finance_delivery_income"
        c.execute(
            f"SELECT i.tracking_number,i.settlement_id FROM {table} f JOIN finance_delivery_bill_items i"
            " ON i.tracking_number=f.tracking_number WHERE f.id=%s",
            (key,),
        )
        source = fetchone(c)
        require(source, "找不到对应的派件运单。")
        parent = source["settlement_id"]
    if parent:
        c.execute("SELECT id FROM finance_delivery_driver_settlements WHERE id=%s FOR UPDATE", (parent,))
        require(fetchone(c), "结算单不存在。")
        c.execute(
            "SELECT tracking_number FROM finance_delivery_driver_settlement_lines WHERE settlement_id=%s", (parent,)
        )
        codes = sorted({r["tracking_number"] for r in fetchall(c)})
    else:
        codes = [source["tracking_number"]]
    require(codes, "缺少结算明细。")
    marks = ",".join(["%s"] * len(codes))
    c.execute(
        "SELECT tracking_number,settlement_id FROM finance_delivery_bill_items WHERE tracking_number IN (" + marks + ")"
        " ORDER BY tracking_number FOR UPDATE",
        tuple(codes),
    )
    tickets = fetchall(c)
    if len(tickets) != len(codes) or any(r["settlement_id"] != parent for r in tickets):
        raise FinanceError("DELIVERY_SETTLEMENT_CHANGED", "运单结算归属已变化，请刷新核对。")
    for source, col in (
        ("finance_delivery_income", "tracking_number"),
        ("finance_driver_adjustments", "tracking_number"),
        ("finance_delivery_driver_settlements", "id"),
    ):
        keys = (
            marks
            if col == "tracking_number"
            else "SELECT settlement_id FROM finance_delivery_bill_items WHERE tracking_number IN (" + marks + ")"
        )
        c.execute(
            f"SELECT book_id FROM {source} WHERE {col} IN ({keys}) AND book_id IS NOT NULL FOR UPDATE", tuple(codes)
        )
        require(all(r["book_id"] == c.book_id for r in fetchall(c)), "该运单已有其他账套的收入或费用，请核对归属。")
    c.execute(
        "SELECT s.book_id FROM finance_voucher_sources s JOIN finance_delivery_bill_items i"
        " ON i.settlement_id=s.source_id WHERE s.kind='delivery' AND s.active=1"
        " AND i.tracking_number IN (" + marks + ") FOR UPDATE",
        tuple(codes),
    )
    require(all(r["book_id"] == c.book_id for r in fetchall(c)), "关联派件凭证属于其他账套。")


def register_driver_payment(repo, data, *, actor, request_id):
    kind = data.get("kind")
    require(kind in PAYMENT_TABLES, "付款来源无效。")
    table = PAYMENT_TABLES[kind]
    key = positive(data.get("id"))
    day = parse_date(data.get("payment_date"), "付款日期")
    require(day <= dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date(), "实际付款日期不能在未来。")

    def work(c):
        repo._lock_open_period(c, str(day)[:7])
        start = repo._load_settings(c)["start_month"]
        require(not start or str(day)[:7] >= start, "付款日期早于当前账套启用月。")
        _scope(c, kind, key)
        column = "payable_total" if kind == "delivery" else "amount"
        business_day = "arrival_to" if kind == "delivery" else "business_date"
        c.execute(
            f"SELECT status,revision,book_id,payment_date,{business_day} business_day,{column} amount FROM {table} WHERE id=%s FOR UPDATE",
            (key,),
        )
        row = fetchone(c)
        if (
            not row
            or row["book_id"] not in (None, repo.book_id)
            or row["status"] not in ("settled", "paid")
            or row["payment_date"] is not None
            or row["revision"] != data.get("revision")
        ):
            raise FinanceError("DELIVERY_SETTLEMENT_CHANGED", "结算单已变更或已登记付款。")
        require(day >= row["business_day"], "付款日不得早于业务日期。")
        require(
            row["amount"] > 0 and parse_amount(data.get("amount"), "实付金额") == row["amount"],
            "请核对实际付款金额与单据应付金额。",
        )
        reserve_payment(c, data.get("account_code"), data.get("reference"), kind, key, data.get("attachment"))
        c.execute(
            f"UPDATE {table} SET book_id=%s,status='paid',paid_by=COALESCE(paid_by,%s),paid_at=COALESCE(paid_at,NOW(6)),"
            "payment_date=%s,revision=revision+1 WHERE id=%s",
            (repo.book_id, actor.label, day, key),
        )
        return {"id": key, "status": "paid", "payment_date": day.isoformat(), "revision": row["revision"] + 1}

    return repo._write(
        request_id=request_id,
        actor=actor,
        action="driver.payment",
        target_type=kind,
        target_id=key,
        payload=data,
        work=work,
    )


def _payment_query(kind):
    adjustment = kind == "adjustment"
    source = "adjustment" if adjustment else "delivery"
    table = PAYMENT_TABLES[source]
    amount = "d.amount" if adjustment else "d.payable_total"
    date = "d.business_date" if adjustment else "d.arrival_to"
    title = "d.tracking_number" if adjustment else "CONCAT('派件',d.id)"
    joins = ""
    filters = ""
    extra = ""
    if kind == "delivery_clear":
        joins = (
            " JOIN finance_voucher_sources v ON v.kind='delivery' AND v.active=1 AND v.source_id=d.id AND v.book_id=d.book_id"
            " JOIN finance_voucher_lines l ON l.voucher_id=v.voucher_id AND l.line_no=v.line_no+1"
            " JOIN finance_accounts a ON a.code=l.account_code AND a.account_type='payable'"
        )
        filters = " AND d.payment_date IS NOT NULL"
        extra = ",l.account_code payable,l.party_id"
    if kind == "adjustment":
        filters = " AND d.payment_date IS NOT NULL"
    return (
        f"SELECT d.id,d.revision,d.status,{amount} amount,COALESCE(d.payment_date,{date}) open_date,"
        f"{title} own_no,n.name customer,d.payment_date,d.book_id,p.reference,p.account_code,p.attachment{extra}"
        f" FROM {table} d JOIN finance_delivery_drivers n ON n.id=d.driver_id"
        f" LEFT JOIN finance_driver_payments p ON p.kind='{source}' AND p.source_id=d.id"
        + joins
        + " WHERE (d.book_id IS NULL OR d.book_id=%s) AND d.status IN ('settled','paid')"
        f" AND {amount}>0 AND (d.status='settled' OR p.id IS NOT NULL)" + filters
    )


def payment_queue(repo, kind, key=None):
    require(kind in PAYMENT_TABLES, "付款类型无效。")

    def read(c):
        money, day = ("payable_total", "arrival_to") if kind == "delivery" else ("amount", "business_date")
        c.execute(
            f"SELECT d.id,d.revision,d.status,d.{money} amount,d.{day} business_date,n.name driver_name"
            f" FROM {PAYMENT_TABLES[kind]} d JOIN finance_delivery_drivers n ON n.id=d.driver_id"
            f" WHERE d.{money}>0 AND d.payment_date IS NULL AND d.status IN ('settled','paid') AND (d.book_id IS NULL OR d.book_id=%s)"
            " AND NOT EXISTS(SELECT 1 FROM finance_voucher_sources s WHERE s.kind=%s AND s.active=1"
            " AND s.source_id=d.id AND s.book_id<>%s)"
            + driver_visibility(repo.book_id, kind)
            + (" AND d.id=%s" if key else "")
            + " ORDER BY d.id DESC",
            (repo.book_id, kind, repo.book_id) + ((positive(key),) if key else ()),
        )
        rows = fetchall(c)
        c.execute(
            "SELECT f.account_code,f.display_name FROM finance_fund_accounts f JOIN finance_accounts a ON a.code=f.account_code"
            " WHERE f.is_enabled=1 AND a.is_active=1 AND a.is_group=0 ORDER BY f.sort_order"
        )
        return json.loads(json_text({"rows": rows, "funds": fetchall(c)}))

    return repo._read(read)


def driver_sources(c, kind, *, month=None, key=None, assigned_only=False):
    require(kind in DRIVER_KINDS, "来源无效。")
    args = ()
    if kind in ("delivery", "delivery_clear", "adjustment"):
        sql = _payment_query(kind)
        args = (c.book_id,)
    elif kind == "delivery_income":
        sql = (
            "SELECT d.id,d.revision,ABS(d.amount) amount,d.amount signed_amount,d.balance_type label,d.balance_order reference,"
            " DATE(d.balance_date) open_date,d.tracking_number own_no,d.book_id FROM finance_delivery_income d"
            " JOIN finance_delivery_income_checks v ON v.tracking_number=d.tracking_number AND v.issue=''"
            " JOIN finance_delivery_bill_items i ON i.tracking_number=d.tracking_number"
            " LEFT JOIN finance_delivery_driver_settlements h ON h.id=i.settlement_id"
            " WHERE d.included=1 AND d.amount<>0 AND (d.book_id IS NULL OR d.book_id=%s)"
            " AND (h.book_id IS NULL OR h.book_id=%s)"
        )
        args = (c.book_id, c.book_id)
    else:
        sql = (
            "SELECT d.id,d.revision,d.amount,d.account_code,d.reference,d.attachment proof_ref,t.driver_name customer,"
            " CONCAT('接货',d.settlement_id) own_no,d.settlement_id,d.book_id,"
            " (SELECT COUNT(*) FROM finance_driver_pickups x WHERE x.settlement_id=d.settlement_id AND x.allocated_at IS NULL) waiting,"
        )
        sql += (
            "d.payment_date open_date"
            if kind == "pickup"
            else "GREATEST(d.payment_date,DATE((SELECT MAX(x.allocated_at) FROM finance_driver_pickups x WHERE x.settlement_id=d.settlement_id))) open_date,"
            " l.account_code suspense,l.party_id"
        )
        sql += " FROM finance_driver_pickup_payments d JOIN finance_driver_pickup_settlements t ON d.settlement_id=t.id"
        if kind == "pickup_cost":
            sql += (
                " JOIN finance_voucher_sources v ON v.kind='pickup' AND v.active=1 AND v.source_id=d.id AND v.book_id=d.book_id"
                " JOIN finance_voucher_lines l ON l.voucher_id=v.voucher_id AND l.line_no=v.line_no"
                " JOIN finance_accounts a ON a.code=l.account_code AND a.account_type IN ('receivable','suspense')"
            )
        sql += " WHERE t.status='paid' AND d.amount=t.payable_total"
    sql += " AND NOT EXISTS(SELECT 1 FROM finance_voucher_sources done WHERE done.active=1 AND done.kind=%s AND done.source_id=d.id)"
    args += (kind,)
    if kind not in ("pickup", "pickup_cost"):
        sql += driver_visibility(c.book_id, kind, assigned=assigned_only)
    if key:
        sql += " AND d.id=%s"
        args += (key,)
    if kind == "pickup_cost":
        sql += " HAVING waiting=0"
    if month:
        sql += (" AND" if kind == "pickup_cost" else " HAVING") + " open_date BETWEEN %s AND %s"
        args += month_bounds(parse_month(month))
    c.execute(sql + (" FOR UPDATE" if key else " ORDER BY open_date,d.id"), args)
    return fetchall(c)


def driver_candidate(c, kind, key, item):
    if kind not in {"pickup", "pickup_cost"}:
        _scope(c, "delivery" if kind == "delivery_clear" else kind, key)
    rows = driver_sources(c, kind, key=key)
    require(len(rows) == 1, "未找到当前账套可入账的司机业务，来源可能已变化或已入账。")
    row = rows[0]
    require(row["amount"] > 0, "零元或负数单据不能作为付款。")
    if kind == "delivery_income":
        # 停用流水只会将发货单标记为待核对，不会冲销原成本或解除关联。
        c.execute(
            "SELECT id FROM finance_order_charges WHERE provider='ronghui' AND account='ronghui_daxiang_s'"
            " AND line_key=%s AND selected_order IS NOT NULL FOR UPDATE",
            (row["reference"],),
        )
        require(not fetchone(c), "该流水已计入发货运输成本，请核实并解除重复关联。")
        row["refund"] = row["signed_amount"] < 0
    if kind == "delivery_clear" or kind == "pickup_cost":
        match = (
            item.get("debit") == row["payable"] if kind == "delivery_clear" else item.get("credit") == row["suspense"]
        )
        require(
            match and (not row["party_id"] or item.get("party_id") == row["party_id"]),
            "请使用原凭证的过渡科目及往来单位。",
        )
    if kind in ("delivery", "delivery_clear", "adjustment", "pickup") and row.get("account_code"):
        require(item.get("credit") == row["account_code"], "贷方必须使用实际付款资金账户。")
    if kind in ("pickup", "pickup_cost") and not row["waiting"]:
        from shared.finance.business import source_differences

        c.execute(
            "SELECT a.amount,a.order_id,o.own_no,o.issue FROM finance_driver_pickups p JOIN finance_driver_pickup_allocations a"
            " ON a.pickup_id=p.id JOIN finance_business_orders o ON o.id=a.order_id AND o.book_id=a.book_id"
            " WHERE p.settlement_id=%s ORDER BY a.id FOR UPDATE",
            (row["settlement_id"],),
        )
        row["allocated"] = fetchall(c)
        require(
            0 < len(row["allocated"]) <= 199 and sum(r["amount"] for r in row["allocated"]) == row["amount"],
            "接货分摊金额或明细数不符。",
        )
        order_ids = sorted({r["order_id"] for r in row["allocated"]})
        require(
            not any(r["issue"] for r in row["allocated"]) and not source_differences(c, order_ids, lock=True),
            "接货费用关联的原始运单已变更或存在异常，请先在开单确认中核对。",
        )
    return row


def bind_driver_source(c, kind, key):
    if kind in ("delivery", "delivery_income"):
        table = "finance_delivery_income" if kind == "delivery_income" else "finance_delivery_driver_settlements"
        c.execute(f"UPDATE {table} SET book_id=%s WHERE id=%s AND book_id IS NULL", (c.book_id, key))


def unresolved_income(c, month):
    start, end = month_bounds(parse_month(month))
    # 实结有异常时待制证列表会隐藏整票。另按未入账的实际结算日检查跨月补结，每票只计一次。
    c.execute(
        "SELECT COUNT(*) n FROM finance_delivery_bill_items i"
        " JOIN finance_delivery_income_checks k ON k.tracking_number=i.tracking_number"
        " WHERE k.issue<>'' AND (i.arrival_date BETWEEN %s AND %s OR EXISTS("
        " SELECT 1 FROM finance_delivery_income f WHERE f.tracking_number=i.tracking_number"
        " AND f.included=1 AND f.amount<>0 AND f.balance_date >= %s AND f.balance_date < %s"
        " AND NOT EXISTS(SELECT 1 FROM finance_voucher_sources s"
        " WHERE s.kind='delivery_income' AND s.active=1 AND s.source_id=f.id)))"
        + driver_visibility(c.book_id, "delivery_income", assigned=True),
        (start, end, start, end + dt.timedelta(days=1)),
    )
    return fetchone(c)["n"]


def guard_driver_reversal(c, book_id, voucher_id):
    c.execute(
        "SELECT 1 FROM finance_voucher_sources s JOIN finance_voucher_sources child ON child.source_id=s.source_id"
        " AND child.book_id=s.book_id AND child.active=1 WHERE s.book_id=%s AND s.voucher_id=%s AND s.active=1"
        " AND ((s.kind='delivery' AND child.kind='delivery_clear') OR (s.kind='pickup' AND child.kind='pickup_cost')) LIMIT 1",
        (book_id, voucher_id),
    )
    require(not fetchone(c), "请先冲销后续核销或接货转成本凭证。")
