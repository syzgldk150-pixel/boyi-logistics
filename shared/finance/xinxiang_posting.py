"""Post only the reviewed, previously unconsumed rows through the common import transaction."""

from decimal import Decimal

from shared.finance.books import positive
from shared.finance.business import require
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.gl.vouchers import parse_voucher
from shared.finance.models import parse_date
from shared.finance.money import quantize_storage
from shared.finance.xinxiang import review
from shared.finance.yunda_routes import apply_routes, chunks

_ACCOUNT_TYPES = {
    "debit": {"receivable"},
    "freight": {"receivable", "fund", "payable", "other", "income"},
    "labels": {"receivable", "fund", "other", "payable", "cost", "expense", "income"},
    "commission": {"income"},
}


def _accounts(c, item, fields):
    codes = [item.get(k) for k in fields]
    require(all(isinstance(code, str) and code for code in codes), "请选齐新湘结账单的入账科目。")
    require(item["debit"] not in codes[1:], "应收与贷方科目不能相同。")
    marks = ",".join(["%s"] * len(codes))
    c.execute(f"SELECT code,account_type,requires_party FROM finance_accounts WHERE code IN ({marks}) "
              "AND is_active=1 AND is_group=0 AND frozen=0 FOR SHARE", tuple(codes))
    accounts = {a["code"]: a for a in fetchall(c)}
    for k, code in zip(fields, codes):
        require(code in accounts and accounts[code]["account_type"] in _ACCOUNT_TYPES[k],
                "请选择符合新湘应收、运费、面单成本和提成用途的末级科目。")
    require(accounts[item["debit"]]["requires_party"], "应收科目须启用往来单位核算。")
    return accounts


def candidate(repo, c, item):
    bill = review(c, item["id"], lock=True)
    group = item.get("mode")
    require(isinstance(group, str) and group in bill["totals"], "没有可入账的明细，请查看待核实项或原凭证。")
    mode = "new" if group == "new" else "delta"
    require(item.get("revision") == bill["revision"], "运单或韵达流水有变化，请刷新结账单后核对。")
    require(item.get("confirmed") is True, "请核对本次实扣、退款和应收金额。")
    total = bill["totals"][group]
    amount = Decimal(total["total"])
    require(amount and item.get("amount") == total["total"], "本次金额为零或与复核金额不符，请刷新。")
    selected = [row for row in bill["rows"] if row.get("group") == group]
    day = parse_date(item.get("posting_date"), "入账日期")
    fields = ["debit", "freight"]
    if mode == "new":
        fields.append("labels")
        if Decimal(total["weight_fee"]):
            fields.append("commission")
    accounts = _accounts(c, item, fields)
    options = {"debit": item["debit"], "party_id": positive(item.get("party_id")), "freight": item["freight"],
               "platform_party_id": positive(item["platform_party_id"]) if item.get("platform_party_id") else None}
    if accounts[item["freight"]]["requires_party"]:
        require(options["platform_party_id"], "运费对应科目需要平台往来单位。")
    if mode == "delta":
        require(all(row["original"] == options for row in selected), "补扣或退款须沿用原应收、预付科目和往来单位。")
        require(all(day >= v["posting_date"] for row in selected for v in row["vouchers"]), "调整日期不能早于原凭证。")
    label = "新湘运费调整" if mode == "delta" else "新湘结账"
    summary = f"{label} #{bill['id']} {bill['start']} 至 {bill['end']}（{len(selected)} 票）"
    lines = []

    def line(field, signed, title):
        if not signed:
            return
        code = item[field]
        party = None
        if accounts[code]["requires_party"]:
            party = options["party_id" if field in ("debit", "commission") else "platform_party_id"]
            require(party, "所选科目需要对应的往来单位。")
        lines.append({"account_code": code, "summary": f"{summary} · {title}", "party_id": party,
                      "debit" if signed > 0 else "credit": abs(signed),
                      "waybill_no": selected[0]["number"] if len(selected) == 1 else None,
                      **{k: item.get(k) for k in ("site_code", "business_line", "project_id")}})

    line("debit", amount, "应收" if amount > 0 else "应收调减")
    freight = Decimal(total["cost"])
    line("freight", -freight, "运费实扣" if freight >= 0 else "运费退款")
    allocated = freight
    if mode == "new":
        for field, key, title in (("labels", "order_fee", "主单成本"), ("labels", "piece_fee", "子单成本"),
                                  ("commission", "weight_fee", "开单提成")):
            value = quantize_storage(total[key])
            line(field, -value, title)
            allocated += value
    # The ledger supports four decimals. Keep the exact charges and show any period-level rounding separately.
    line("commission" if "commission" in fields else "freight", allocated - amount, "整期舍入尾差")
    voucher = parse_voucher({"posting_date": day, "summary": summary, "lines": lines})
    voucher["voucher_type"] = "business_doc"
    repo._check_postable_accounts(c, voucher["lines"], voucher)
    fees = [f for row in selected for f in row["charges"] if not f["xinxiang_posting_id"]]
    require(len({f["id"] for f in fees}) == len(fees) and -sum(f["amount"] for f in fees) == freight,
            "实际扣款明细与本次结账金额不一致。")
    snapshot = {"mode": mode, "total": total, "options": options, "revision": bill["revision"],
                "originals": {r["number"]: bill["originals"][r["number"]] for r in selected},
                "charges": {r["number"]: [f for f in r["charges"] if not f["xinxiang_posting_id"]] for r in selected}}
    return {"id": bill["id"], "basis": bill["bases"][group], "amount": amount,
            "revision": bill["revision"], "snapshot": snapshot,
            "keys": [f"yunda:{bill['account']}:{r['number']}" for r in selected],
            "charge_ids": [f["id"] for f in fees]}, voucher


def bind(c, row, voucher_id):
    ownership = apply_routes(c, dict.fromkeys(row["keys"], "xinxiang"), statement=True)
    require(set(ownership.values()) == {"xinxiang"}, "取件员归属有变化，请重新核对。")
    c.execute("INSERT INTO finance_xinxiang_postings(statement_id,basis_statement_id,voucher_id,snapshot) "
              "VALUES(%s,%s,%s,%s)", (row["id"], row["basis"], voucher_id, json_text(row["snapshot"])))
    posting = c.lastrowid
    for part, marks in chunks(sorted(row["charge_ids"])):
        c.execute("UPDATE finance_order_charges SET xinxiang_posting_id=%s WHERE book_id=%s AND provider='yunda' "
                  f"AND selected_order IS NULL AND inactive=0 AND xinxiang_posting_id IS NULL AND id IN ({marks})",
                  (posting, c.book_id, *part))
        require(c.rowcount == len(part), "部分扣款已被占用，请重新核对。")
    return posting


def release(c, voucher_id):
    c.execute("SELECT id,basis_statement_id FROM finance_xinxiang_postings WHERE voucher_id=%s", (voucher_id,))
    posting = fetchone(c)
    if not posting:
        return
    c.execute(
        "SELECT 1 FROM finance_xinxiang_postings p JOIN finance_voucher_sources s "
        "ON s.kind='xinxiang' AND s.active_id=p.id AND s.book_id=p.book_id "
        "WHERE p.basis_statement_id=%s AND p.id>%s LIMIT 1", (posting["basis_statement_id"], posting["id"]),
    )
    require(not fetchone(c), "同一结账单已有后续分批入账、补扣或退款，请按倒序更正，避免整期尾差变化。")
    c.execute("UPDATE finance_order_charges SET xinxiang_posting_id=NULL WHERE book_id=%s AND xinxiang_posting_id=%s",
              (c.book_id, posting["id"]))
