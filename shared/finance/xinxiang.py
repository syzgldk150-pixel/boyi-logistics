"""新湘结账单归集与复核。保留开单依据，实扣以本账套的韵达流水为准。"""

import json
from collections import defaultdict
from decimal import Decimal, localcontext

from shared.finance.books import positive
from shared.finance.business import require
from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.errors import FinanceValidationError
from shared.finance.models import month_bounds, parse_month
from shared.finance.yunda_routes import apply_routes, chunks, routes

_FIELDS = ("运单编号", "发件日期", "取件员", "件数", "结算重量", "录单运费")


def _source(statement):
    from shared.xinxiang_reconciliation import RATES, validate_statement

    try:
        validate_statement(statement)
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        raise FinanceValidationError("请先核对完整的新湘结账单，空单或明细与汇总不符不能导入。") from exc
    account = statement.get("account_id")
    require(isinstance(account, str) and account == account.strip() and 0 < len(account) <= 120
            and ":" not in account, "请核对韵达业务账号。")
    rows = [{k: row[k] for k in _FIELDS} for row in statement["rows"]]
    require(all(len(r["运单编号"]) <= 100 and ":" not in r["运单编号"] for r in rows), "新湘运单编号不规范。")
    rows.sort(key=lambda r: r["运单编号"])
    return {"account": account, "start": statement["start"], "end": statement["end"], "rows": rows,
            "rates": {k: str(v) for k, v in RATES.items()}, "summary": statement["summary"]}


def _ordinary(c, keys):
    """Return a conflict without revealing other books' order or voucher information."""
    found = {}
    for part, marks in chunks(sorted(keys)):
        c.execute(f"SELECT source_key FROM finance_legacy_order_keys WHERE source_key IN ({marks})", part)
        for r in fetchall(c):
            found[r["source_key"]] = {"reason": "原单已有历史记账记录，请核实。", "vouchers": []}
        c.execute(
            "SELECT l.source_key,o.book_id,COALESCE(o.merged_into,o.id) order_id,v.id,v.voucher_no,v.posting_date "
            "FROM finance_business_links l JOIN finance_business_orders o ON o.id=l.order_id "
            "LEFT JOIN finance_voucher_sources s ON s.source_id=COALESCE(o.merged_into,o.id) "
            "AND s.book_id=o.book_id AND s.book_id=%s AND s.kind IN ('revenue','cost') AND s.active=1 "
            "LEFT JOIN finance_vouchers v ON v.id=s.voucher_id AND v.book_id=s.book_id "
            f"WHERE l.source_key IN ({marks}) AND o.dispatch_status<>'excluded' ORDER BY v.id",
            (c.book_id, *part),
        )
        for r in fetchall(c):
            item = found.setdefault(r["source_key"], {"reason": "普通开单已占用，请核对原记录。", "vouchers": []})
            if r["book_id"] == c.book_id:
                item["order_id"] = r["order_id"]
                if r["id"]:
                    item["vouchers"].append({k: r[k] for k in ("id", "voucher_no", "posting_date")})
    return found


def _charges(c, account, numbers, lock):
    fees = defaultdict(list)
    foreign = set()
    for part, marks in chunks(numbers):
        c.execute(
            "SELECT id,book_id,waybill,amount,business_date,label,line_key,revision,selected_order,xinxiang_posting_id "
            "FROM finance_order_charges WHERE provider='yunda' AND account=%s AND inactive=0 "
            f"AND waybill IN ({marks}) ORDER BY id" + (" FOR UPDATE" if lock else ""), (account, *part),
        )
        for f in fetchall(c):
            number = f.pop("waybill")
            if f.pop("book_id") != c.book_id:
                foreign.add(number)
            else:
                fees[number].append(f)
    return fees, foreign


def _history(c, fees):
    ids = sorted({f["xinxiang_posting_id"] for lines in fees.values() for f in lines if f["xinxiang_posting_id"]})
    prior = {}
    for part, marks in chunks(ids):
        c.execute(
            "SELECT p.id,p.statement_id,p.snapshot,p.voucher_id,v.voucher_no,v.posting_date FROM finance_xinxiang_postings p "
            "JOIN finance_vouchers v ON v.id=p.voucher_id JOIN finance_voucher_sources s "
            "ON s.kind='xinxiang' AND s.active_id=p.id AND s.book_id=p.book_id AND s.voucher_id=v.id "
            f"WHERE p.id IN ({marks})", part,
        )
        for p in fetchall(c):
            snapshot = json.loads(p["snapshot"])
            prior[p["id"]] = {
                "id": p["voucher_id"], "voucher_no": p["voucher_no"], "posting_date": p["posting_date"],
                "statement_id": p["statement_id"], "total": snapshot["total"],
                "mode": snapshot["mode"], "options": snapshot["options"], "originals": snapshot["originals"],
            }
    require(len(prior) == len(ids), "新湘原凭证与已用流水不一致，请核对。")
    return prior


def _line(row, key, ownership, ordinary, fees, foreign, prior):
    number = row["运单编号"]
    charges = fees[number]
    history = [prior[k] for k in sorted({f["xinxiang_posting_id"] for f in charges if f["xinxiang_posting_id"]})]
    item = {"number": number, "day": row["发件日期"], "picker": row["取件员"], "pieces": int(row["件数"]),
            "weight": row["结算重量"], "recorded": row["录单运费"], "charges": charges, "status": "pending",
            "actual": None, "difference": None,
            "vouchers": [{k: h[k] for k in ("id", "voucher_no", "posting_date")} for h in history]}
    if key in ordinary:
        item.update(ordinary[key])
    elif ownership.get(key) not in ("xinxiang", "unverified"):
        item["reason"] = "取件员归属待核实，请核对原站后重新拉取。"
    elif number in foreign:
        item["reason"] = "扣款账套不一致，请核对归属。"
    elif not charges:
        item["reason"] = "未匹配实扣，请先归集韵达交易明细。"
    elif any(f["selected_order"] for f in charges):
        item["reason"] = "流水已被普通开单选用，请核对该原单。"
    else:
        net = -sum((f["amount"] for f in charges), Decimal(0))
        pending = -sum((f["amount"] for f in charges if not f["xinxiang_posting_id"]), Decimal(0))
        item.update(actual=net, difference=net - Decimal(row["录单运费"]), outstanding=pending)
        originals = [h for h in history if h["mode"] == "new"]
        if history and (len(originals) != 1 or originals[0]["originals"].get(number) != row):
            item["reason"] = "原凭证对应的运单资料有变化，请核对原单。"
        elif net < 0:
            item["reason"] = "退款大于已归集扣款，请核实流水是否齐全。"
        elif not history:
            item["status"] = "new"
        elif pending:
            item.update(status="delta", original=originals[0]["options"], original_id=originals[0]["id"],
                        original_no=originals[0]["voucher_no"], basis_statement_id=originals[0]["statement_id"])
        else:
            item["status"] = "posted"
    return item


def _previous(c, basis_ids):
    """A later sheet may contain only one ticket of the original period. Read all its active batches."""
    amounts = defaultdict(lambda: (Decimal(0), Decimal(0)))
    with localcontext() as ctx:
        ctx.prec = 50
        for part, marks in chunks(sorted(basis_ids)):
            c.execute(
                "SELECT p.basis_statement_id,JSON_UNQUOTE(JSON_EXTRACT(p.snapshot,'$.mode')) AS mode,"
                "JSON_EXTRACT(p.snapshot,'$.total') AS total "
                "FROM finance_xinxiang_postings p JOIN finance_voucher_sources s "
                "ON s.kind='xinxiang' AND s.active_id=p.id AND s.book_id=p.book_id AND s.voucher_id=p.voucher_id "
                f"WHERE p.basis_statement_id IN ({marks})", part,
            )
            for post in fetchall(c):
                basis = post["basis_statement_id"]
                exact, billed = amounts[basis]
                total = json.loads(post["total"])
                exact += Decimal(total["cost"])
                require(post["mode"] in ("new", "delta"), "新湘原凭证类型异常，请核对。")
                if post["mode"] == "new":
                    exact += sum(Decimal(total[k]) for k in ("piece_fee", "order_fee", "weight_fee"))
                amounts[basis] = exact, billed + Decimal(total["total"])
    return amounts


def review(c, statement_id, *, lock=False):
    from shared.xinxiang_reconciliation import settlement_adjustment, settlement_totals

    c.execute("SELECT id,origin,digest,snapshot,created_at FROM finance_xinxiang_statements WHERE id=%s",
              (positive(statement_id),))
    stored = fetchone(c)
    require(stored, "当前账套没有这张新湘结账单。")
    source = json.loads(stored["snapshot"])
    account = source["account"]
    require(stored["digest"] == request_sha256("xinxiang", account, source), "结账单来源与导入时不一致。")
    by_no = {r["运单编号"]: r for r in source["rows"]}
    keys = {n: f"yunda:{account}:{n}" for n in by_no}
    ownership = routes(c, keys.values(), lock=lock)
    ordinary = _ordinary(c, keys.values())
    fees, foreign = _charges(c, account, list(by_no), lock)
    prior = _history(c, fees)
    details = [_line(row, keys[n], ownership, ordinary, fees, foreign, prior) for n, row in by_no.items()]
    counts = {k: sum(d["status"] == k for d in details) for k in ("new", "posted", "delta", "pending")}
    require(sum(counts.values()) == source["summary"]["orders"] == len(details), "结账单票数不一致。")
    rates = {k: Decimal(v) for k, v in source["rates"].items()}
    totals = {}
    groups = defaultdict(list)
    original_ids = {d["original_id"] for d in details if d["status"] == "delta"}
    for d in details:
        if d["status"] in ("new", "delta"):
            # Adjustments from different original vouchers may have different parties and accounts.
            group = f"delta-{d['original_id']}" if d["status"] == "delta" and len(original_ids) > 1 else d["status"]
            d["group"] = group
            groups[group].append(d)
    bases = {group: stored["id"] if group == "new" else selected[0]["basis_statement_id"]
             for group, selected in groups.items()}
    previous = _previous(c, set(bases.values()))
    for group, selected in groups.items():
        exact, billed = previous[bases[group]]
        freight = sum((d["outstanding"] for d in selected), Decimal(0))
        if group == "new":
            totals[group] = settlement_totals([by_no[d["number"]] for d in selected], freight=freight, rates=rates,
                                              carry=exact - billed)
        else:
            totals[group] = {"orders": len(selected), **settlement_adjustment(freight, exact, billed),
                             "original_no": selected[0]["original_no"], "options": selected[0]["original"]}
    # Changes to a matched flow, including two changes with an unchanged net, invalidate the preview.
    revision = request_sha256("xinxiang.review", stored["digest"], [details, totals])
    return {**({"originals": by_no, "bases": bases} if lock else {}),
            "id": stored["id"], "origin": stored["origin"], "revision": revision,
            "start": source["start"], "end": source["end"], "account": account, "summary": source["summary"],
            "rows": details, "counts": counts, "totals": totals, "rates": source["rates"],
            "postings": [{k: p[k] for k in ("id", "voucher_no", "posting_date", "statement_id", "mode", "total")}
                         for _, p in sorted(prior.items())]}


class XinxiangMixin:
    def stage_xinxiang(self, statement, *, actor, request_id, origin="system"):
        source = _source(statement)
        require(origin in ("system", "excel"), "请选择结账单来源。")
        account = source["account"]
        digest = request_sha256("xinxiang", account, source)

        def save(c):
            c.execute("SELECT id FROM finance_xinxiang_statements WHERE digest=%s", (digest,))
            existing = fetchone(c)
            # A matching system preview can verify tickets first staged by Excel, without replacing the snapshot.
            if not existing or origin == "system":
                keys = [f"yunda:{account}:" + r["运单编号"] for r in source["rows"]]
                routes(c, keys, ensure=True)
                if origin == "system":
                    ordinary = _ordinary(c, keys)
                    apply_routes(c, {k: "xinxiang" for k in keys if k not in ordinary}, statement=True)
            if existing:
                return {"id": existing["id"], "duplicate": True, "end": source["end"]}
            c.execute(
                "INSERT INTO finance_xinxiang_statements(account,date_from,date_to,origin,digest,snapshot,actor) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (account, source["start"], source["end"], origin, digest, json_text(source), actor.actor_id),
            )
            return {"id": c.lastrowid, "duplicate": False, "end": source["end"]}

        return self._write(request_id=request_id, action="xinxiang.stage", target_type="xinxiang", target_id=digest,
                           actor=actor, payload={"digest": digest, "origin": origin}, work=save)

    def xinxiang_statement(self, statement_id):
        return self._read(lambda c: json.loads(json_text(review(c, statement_id))))

    @staticmethod
    def _accounts(c):
        from shared.finance.platform_bills import bill_account_ids

        c.execute("SELECT DISTINCT account FROM finance_order_charges WHERE provider='yunda' "
                  "AND book_id=%s AND inactive=0", (c.book_id,))
        return sorted(set(bill_account_ids("yunda")) | {r["account"] for r in fetchall(c)})

    def xinxiang_accounts(self):
        return self._read(self._accounts)

    def xinxiang_list(self, month):
        start, end = month_bounds(parse_month(month))

        def read(c):
            c.execute("SELECT id,account,date_from,date_to,origin,JSON_EXTRACT(snapshot,'$.summary') summary "
                      "FROM finance_xinxiang_statements WHERE date_to>=%s AND date_from<=%s ORDER BY id DESC",
                      (start, end))
            items = fetchall(c)
            for item in items:
                item["summary"] = json.loads(item["summary"])
            return json.loads(json_text({"items": items, "accounts": self._accounts(c)}))

        return self._read(read)
