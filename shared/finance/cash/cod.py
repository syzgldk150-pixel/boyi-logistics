"""代收本金按运单和往来单位管理，渠道及交易标识随有效分录。"""

from collections import defaultdict
from decimal import Decimal

from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import optional_text, parse_date
from shared.finance.rules.doc_rules import is_cancelled


def cod_fields(data):
    return {
        name: optional_text(data.get(name), label, limit)
        for name, label, limit in [
            ("waybill_no", "运单号", 128),
            ("cod_channel", "收返渠道", 16),
            ("trade_ref", "原始收付编号", 128),
        ]
    }


def record_cod(cursor, vid, entry):
    cursor.execute(
        "SELECT id,waybill_no,party_id,posting_date FROM finance_gl_entries WHERE voucher_id=%s AND is_cancelled=0 AND account_code='224101'",
        (vid,),
    )
    row = fetchone(cursor)
    if not row:
        if entry.get("cod_channel") or entry.get("trade_ref"):
            raise FinanceValidationError("只有代收货款需要填写收返渠道和编号。")
        return
    if (
        not row["waybill_no"]
        or not row["party_id"]
        or entry.get("cod_channel") not in ("platform", "offline")
        or not entry.get("trade_ref")
    ):
        raise FinanceValidationError("收返代收款须指定运单号、往来单位、渠道和原始收付编号。")
    # Serialize identities across funding accounts. Prior cancelled GL rows are not active claims.
    cursor.execute("SELECT code FROM finance_accounts WHERE code='224101' FOR UPDATE")
    cursor.fetchone()
    cursor.execute(
        "SELECT g.id FROM finance_cod_refs r JOIN finance_gl_entries g ON g.id=r.entry_id WHERE g.is_cancelled=0 AND r.trade_ref=%s LIMIT 1",
        (entry["trade_ref"],),
    )
    if fetchone(cursor):
        raise FinanceError("COD_DUPLICATE", "原始收付编号已记账，请核对平台与银行流水。")
    cursor.execute(
        "SELECT posting_date,party_id,credit-debit AS amount FROM finance_gl_entries WHERE waybill_no=%s AND account_code='224101' AND is_cancelled=0 ORDER BY posting_date,id",
        (row["waybill_no"],),
    )
    balance = Decimal(0)
    collected = Decimal(0)
    for fact in fetchall(cursor):
        if fact["party_id"] != row["party_id"]:
            raise FinanceError("COD_PARTY", "同一运单已关联其他往来单位。")
        balance += fact["amount"]
        if balance < 0:
            raise FinanceError("COD_OVERPAID", "该运单返还金额超过已收金额。")
        collected += max(fact["amount"], 0)
    cursor.execute("SELECT status,cod_amount FROM boyi_waybills WHERE waybill_no=%s", (row["waybill_no"],))
    bills = fetchall(cursor)
    if len(bills) > 1 or (bills and is_cancelled(bills[0])):
        raise FinanceError("COD_WAYBILL", "运单已取消或关联不唯一。")
    if bills and bills[0]["cod_amount"] not in (None, "") and collected > Decimal(str(bills[0]["cod_amount"])):
        raise FinanceError("COD_EXCESS", "收款超过运单应代收金额。")
    cursor.execute(
        "INSERT INTO finance_cod_refs(entry_id,channel,trade_ref) VALUES(%s,%s,%s)",
        (row["id"], entry["cod_channel"], entry["trade_ref"]),
    )


def cod_report(cursor, end):
    cursor.execute(
        "SELECT g.waybill_no,g.party_id,p.name,g.credit,g.debit,r.channel,r.trade_ref,g.voucher_id,g.posting_date FROM finance_gl_entries g"
        " LEFT JOIN finance_cod_refs r ON r.entry_id=g.id LEFT JOIN finance_parties p ON p.id=g.party_id"
        " WHERE g.account_code='224101' AND g.is_cancelled=0 AND g.posting_date<=%s ORDER BY g.posting_date,g.id",
        (end,),
    )
    facts = fetchall(cursor)
    cursor.execute(
        "SELECT waybill_no,cod_amount,status FROM boyi_waybills WHERE open_date<=%s AND cod_amount IS NOT NULL AND cod_amount>0",
        (end,),
    )
    bills = defaultdict(list)
    for b in fetchall(cursor):
        if not is_cancelled(b):
            bills[b["waybill_no"]].append(b["cod_amount"])
    groups = defaultdict(list)
    for f in facts:
        groups[f["waybill_no"], f["party_id"]].append(f)
    for no in bills.keys() - {key[0] for key in groups}:
        groups[no, None] = []
    out = []
    for (no, pid), items in groups.items():
        incoming = sum((i["credit"] for i in items), Decimal(0))
        paid = sum((i["debit"] for i in items), Decimal(0))
        expected = str(bills[no][0]) if len(bills[no]) == 1 else None
        risk = (
            not no
            or expected is None
            or any(not i["trade_ref"] for i in items)
            or paid > incoming
            or incoming > Decimal(expected)
        )
        status = (
            "待核实"
            if risk
            else "未收齐"
            if incoming < Decimal(expected)
            else "已结清"
            if incoming == paid
            else "部分返还"
            if paid
            else "待返还"
        )
        out.append(
            dict(
                waybill_no=no,
                party_id=pid,
                party=items[0]["name"] if items else None,
                expected=expected,
                received=str(incoming),
                paid=str(paid),
                due=str(incoming - paid),
                status=status,
                channels=sorted({i["channel"] for i in items if i["channel"]}),
                voucher_ids=[i["voucher_id"] for i in items],
            )
        )
    return out


class CodMixin:
    def cod_report(self, as_of):
        end = parse_date(as_of, "截止日期")
        return self._read(lambda c: {"as_of": str(end), "rows": cod_report(c, end)})
