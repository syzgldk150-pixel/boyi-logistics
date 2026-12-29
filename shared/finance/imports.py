"""Reviewable source-to-voucher pipeline. Preview and commit execute identical rules."""

import json
from decimal import Decimal

from shared.finance.books import denied, positive
from shared.finance.business import owned, require, selected, valid_cost, source_differences
from shared.finance.cash.cod import record_cod
from shared.finance.cash.journal import parse_journal
from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.errors import FinanceError
from shared.finance.driver_finance import DRIVER_KINDS, bind_driver_source, driver_candidate
from shared.finance.gl.vouchers import parse_voucher
from shared.finance.order_posting import delta_candidate, selection_key
from shared.finance.settlement import validate_receipt_accounts
from shared.finance.models import month_bounds, parse_month, parse_date
from shared.finance import xinxiang_posting
from shared.finance.yunda_routes import require_ordinary

KINDS = {
    "revenue": "开单收入",
    "revenue_delta": "收入差额",
    "cost_delta": "成本差额",
    "cost": "运输成本",
    "cash": "出纳流水",
    **DRIVER_KINDS,
    "platform": "平台资金结算",
    "xinxiang": "新湘结账单",
}


def active(c, kind, key):
    c.execute(
        "SELECT voucher_id FROM finance_voucher_sources WHERE kind=%s AND source_id=%s AND active=1 FOR UPDATE",
        (kind, key),
    )
    return fetchone(c)


def register_cash(repo, c, entry, actor, statement=None, attachment=None):
    repo._lock_open_period(c, entry["period_month"])
    voucher = repo._journal_voucher(c, entry)
    start = repo._load_settings(c)["start_month"]
    require(not start or entry["period_month"] >= start, "登记日期早于启用月份。")
    if statement:
        c.execute("SELECT id FROM finance_cash_registrations WHERE statement_id=%s", (statement,))
        require(not c.fetchone(), "该银行流水已有登记。")
        if entry["direction"] == "out":
            c.execute(
                "SELECT p.id FROM finance_driver_payments p JOIN finance_source_lines l ON l.id=%s"
                " LEFT JOIN finance_delivery_driver_settlements d ON p.kind='delivery' AND d.id=p.source_id AND d.book_id=p.book_id"
                " LEFT JOIN finance_driver_adjustments a ON p.kind='adjustment' AND a.id=p.source_id AND a.book_id=p.book_id"
                " LEFT JOIN finance_driver_pickup_settlements t ON p.kind='pickup' AND t.id=p.source_id"
                " WHERE p.account_code=%s AND l.amount<0 AND TRIM(l.reference)<>''"
                " AND CAST(TRIM(l.reference) AS BINARY)=CAST(p.reference AS BINARY)"
                " AND COALESCE(d.payable_total,a.amount,t.payable_total)=-l.amount LIMIT 1 FOR UPDATE",
                (statement, entry["account_code"]),
            )
            require(not fetchone(c), "该银行支出已登记司机付款，请核对付款凭证，不能重复生成日记账。")
    common = (entry["posting_date"], entry["account_code"], entry["direction"], entry["amount"])
    c.execute(
        "INSERT INTO finance_cash_registrations(posting_date,account_code,direction,amount,payload,statement_id,actor)"
        " VALUES(%s,%s,%s,%s,%s,%s,%s)",
        (
            *common,
            json_text({"entry": entry, "attachment": attachment, "counter": voucher["lines"][1]["account_code"]}),
            statement,
            actor.actor_id,
        ),
    )
    return {"id": c.lastrowid, "status": "pending"}


def pair(c, row, options, kind):
    day = row["open_date"]
    amount = row["amount"]
    summary = KINDS[kind] + " " + row["own_no"]
    debit, credit = options.get("debit"), options.get("credit")
    require(debit and credit and debit != credit, "请选择不同的借方和贷方科目。")
    c.execute(
        "SELECT code,account_type,requires_party FROM finance_accounts WHERE code IN (%s,%s) AND is_active=1 AND is_group=0",
        (debit, credit),
    )
    accounts = {a["code"]: a for a in fetchall(c)}
    require(len(accounts) == 2, "科目不存在或不是有效末级科目。")
    funds = {"cash", "bank", "fund"}
    valid = {
        "revenue": ({"receivable"}, {"income"}),
        "cost": ({"cost", "expense"}, {"payable"} | funds),
        "delivery": ({"cost", "expense"}, funds if row.get("payment_date") else {"payable"}),
        "delivery_clear": ({"payable"}, funds),
        "adjustment": ({"cost", "expense"}, funds),
        "delivery_income": ({"receivable", "fund"}, {"income"}),
        "pickup": ({"receivable","suspense"} if row.get("waiting") else {"cost","expense"}, funds),
        "pickup_cost": ({"cost","expense"}, {"receivable","suspense"}),
        "platform": ({"payable"}, funds),
    }
    sides = valid[kind.removesuffix("_delta")]
    require(
        accounts[debit]["account_type"] in sides[0] and accounts[credit]["account_type"] in sides[1],
        "所选借贷科目与业务类型不符。",
    )
    if row.get("cross_month"):
        require(accounts[credit]["account_type"] == "payable", "跨月扣款请通过应付科目过渡。")
    if kind == "cost" and row.get("cost_mode") == "accrual":
        require(accounts[credit]["account_type"] == "payable", "扣款前核定的运输成本须先计入应付。")
    lines = []
    for code, side in ((debit, "debit"), (credit, "credit")):
        party = options.get("party_id") if accounts[code]["requires_party"] else None
        require(not accounts[code]["requires_party"] or party, "所选科目需要往来单位。")
        lines.append(
            {
                "account_code": code,
                side: amount,
                "party_id": party,
                "waybill_no": row["own_no"],
                "site_code": options.get("site_code"),
                "business_line": options.get("business_line"),
                "project_id": options.get("project_id"),
                "summary": summary,
            }
        )
    if row.get("allocated"):
        lines = [dict(lines[0], waybill_no=a["own_no"], debit=a["amount"]) for a in row["allocated"]] + [lines[1]]
    if row.get("refund"):
        lines[0]["credit"] = lines[0].pop("debit")
        lines[1]["debit"] = lines[1].pop("credit")
        lines.reverse()
        summary = (KINDS[kind]+"调减 " if kind.endswith("_delta") else
                   "派件收入调整 " if kind=="delivery_income" else "平台退款 ") + row["own_no"]
        for line in lines:
            line["summary"] = summary
    voucher = parse_voucher({"posting_date": str(day), "summary": summary, "lines": lines})
    voucher["voucher_type"] = "business_doc"
    return voucher


def pending_platform(c, book_id, *, month=None, fee_id=None):
    # Each deduction or refund clears its own share of the original payable on its actual date.
    where = "f.id=%s" if fee_id else "f.business_date BETWEEN %s AND %s"
    args = (fee_id,) if fee_id else month_bounds(parse_month(month))
    c.execute(
        "SELECT f.id,f.revision,f.business_date open_date,f.line_key,f.amount signed_amount,f.label,"
        "o.own_no,o.id order_id,o.customer,o.issue,l.account_code payable,l.party_id"
        " FROM finance_order_charges f JOIN finance_business_orders o ON o.id=f.selected_order AND o.book_id=f.book_id"
        " JOIN finance_voucher_sources s ON s.kind='cost' AND s.active=1 AND s.source_id=o.id AND s.book_id=o.book_id"
        " JOIN finance_voucher_lines l ON l.voucher_id=s.voucher_id AND l.line_no=s.line_no+1"
        " JOIN finance_accounts a ON a.code=l.account_code AND a.account_type='payable'"
        " WHERE f.book_id=%s AND f.inactive=0 AND f.amount<>0 AND "
        + where
        + " AND NOT EXISTS(SELECT 1 FROM finance_voucher_sources p WHERE p.kind='platform' AND p.source_id=f.id AND p.active=1)"
        " ORDER BY f.business_date,f.id" + (" FOR UPDATE" if fee_id else ""),
        (book_id, *args),
    )
    rows = fetchall(c)
    for row in rows:
        row["refund"] = row["signed_amount"] > 0
        row["amount"] = abs(row["signed_amount"])
    return rows


class ImportMixin:
    def platform_payments(self, month):
        return self._read(lambda c: json.loads(json_text(pending_platform(c, self.book_id, month=month))))

    def cash_registrations(self, month, *, date_from="", date_to=""):
        start, end = month_bounds(parse_month(month))
        if date_from or date_to:
            start = parse_date(date_from, "开始日期")
            end = parse_date(date_to, "结束日期")
            require(0 <= (end - start).days <= 366, "出纳查询范围最多一年。")

        def read(c):
            c.execute(
                "SELECT r.*,s.voucher_id,COALESCE((SELECT SUM(x.amount) FROM finance_order_receipts x "
                "WHERE x.registration_id=r.id),0) allocated FROM finance_cash_registrations r LEFT JOIN finance_voucher_sources s"
                " ON s.source_id=r.id AND s.kind='cash' AND s.active=1 AND s.book_id=r.book_id"
                " WHERE r.posting_date BETWEEN %s AND %s ORDER BY r.posting_date,r.id",
                (start, end),
            )
            rows = fetchall(c)
            for r in rows:
                data = json.loads(r.pop("payload"))
                r["available_amount"] = r["amount"] - r["allocated"]
                r.update(data["entry"])
                r["counter_account"] = data["counter"]
                r["attachment"] = data.get("attachment")
                r["status"] = "posted" if r["voucher_id"] else ("returned" if r["returned"] else "pending")
            return json.loads(json_text(rows))

        return self._read(read)

    def save_registration(self, data, *, actor, request_id):
        def work(c):
            if data.get("reason"):
                if self.capability != "ledger" or not data.get("id"):
                    denied()
                require(
                    isinstance(data["reason"], str) and 0 < len(data["reason"].strip()) <= 255,
                    "请填写退回原因（最多 255 字）。",
                )
            if data.get("id"):
                key = positive(data["id"])
                c.execute("SELECT * FROM finance_cash_registrations WHERE id=%s FOR UPDATE", (key,))
                row = fetchone(c)
                require(
                    row and row["revision"] == data.get("revision") and not active(c, "cash", key),
                    "流水已更新或已入账。",
                )
                self._lock_open_period(c, str(row["posting_date"])[:7])
                c.execute("SELECT id FROM finance_order_receipts WHERE registration_id=%s LIMIT 1", (key,))
                require(not fetchone(c), "收付款已关联客户结算，请先核实关联记录。")
                if data.get("reason"):
                    require(not row["returned"], "该登记已退回，请刷新。")
                    c.execute(
                        "UPDATE finance_cash_registrations SET returned=%s,revision=revision+1 WHERE id=%s",
                        (data["reason"], key),
                    )
                    return {"id": key}
                require(row["statement_id"] is None, "银行流水需要在原始对账单中核对。")
            entry = parse_journal(data.get("entry", data))
            attachment = data.get("attachment")
            if attachment:
                require(
                    isinstance(attachment, str)
                    and attachment.startswith(("data:image/jpeg;base64,", "data:image/png;base64,"))
                    and len(attachment) < 400000,
                    "请上传不超过 290 KB 的 JPG 或 PNG 凭据。",
                )
            if not data.get("id"):
                return register_cash(self, c, entry, actor, attachment=attachment)
            self._lock_open_period(c, entry["period_month"])
            other = self._journal_voucher(c, entry)["lines"][1]["account_code"]
            c.execute(
                "UPDATE finance_cash_registrations SET posting_date=%s,account_code=%s,direction=%s,amount=%s,payload=%s,"
                "returned='',revision=revision+1 WHERE id=%s",
                (
                    entry["posting_date"],
                    entry["account_code"],
                    entry["direction"],
                    entry["amount"],
                    json_text({"entry": entry, "counter": other, "attachment": attachment}),
                    key,
                ),
            )
            return {"id": key, "status": "pending"}

        return self._write(
            request_id=request_id,
            action="cash.register",
            target_type="registration",
            target_id="cash",
            payload=data,
            actor=actor,
            work=work,
        )

    def import_history(self, month):
        start, end = month_bounds(parse_month(month))

        def read(c):
            c.execute(
                "SELECT s.kind,s.source_id,s.line_no,s.amount,s.active,v.id,v.voucher_no,v.posting_date,v.status,v.reviewed_at"
                ",p.statement_id AS xinxiang_id,x.date_to AS xinxiang_end"
                " FROM finance_voucher_sources s JOIN finance_vouchers v ON s.voucher_id=v.id AND s.book_id=v.book_id"
                " LEFT JOIN finance_xinxiang_postings p ON s.kind='xinxiang' AND s.source_id=p.id AND s.book_id=p.book_id"
                " LEFT JOIN finance_xinxiang_statements x ON x.id=p.statement_id AND x.book_id=p.book_id"
                " WHERE s.book_id=%s AND v.posting_date BETWEEN %s AND %s ORDER BY v.id DESC,s.line_no",
                (self.book_id, start, end),
            )
            return json.loads(json_text(fetchall(c)))

        return self._read(read)

    def _candidate(self, c, kind, item):
        key = positive(item["id"])
        if kind != "xinxiang" and active(c, kind, key):
            raise FinanceError("SOURCE_POSTED", "来源已经入账，请核对凭证。")
        if kind == "cash":
            c.execute("SELECT * FROM finance_cash_registrations WHERE id=%s FOR UPDATE", (key,))
            row = fetchone(c)
            require(row and not row["returned"], "流水不存在或已退回。")
            data = json.loads(row["payload"])
            e = data["entry"]
            e["amount"] = Decimal(e["amount"])
            voucher = self._journal_voucher(c, e)
            c.execute("SELECT name FROM finance_cash_categories WHERE id=%s", (e["category_id"],))
            if fetchone(c)["name"] == "收运费":
                c.execute(
                    "SELECT account_type FROM finance_accounts WHERE code=%s", (voucher["lines"][1]["account_code"],)
                )
                require(fetchone(c)["account_type"] == "receivable", "运费收款须冲减应收，请先调整分类科目。")
            require(data["counter"] == voucher["lines"][1]["account_code"], "收支分类科目已变化，请重新登记。")
            if row["statement_id"]:
                self._locked_sides(c, row["account_code"], [row["statement_id"]], [])
            row["entry"] = e
        elif kind == "xinxiang":
            row, voucher = xinxiang_posting.candidate(self, c, item)
        elif kind in ("revenue_delta", "cost_delta"):
            row, original_options = delta_candidate(c, kind, key)
            voucher = pair(c, row, original_options, kind)
        elif kind == "platform":
            pending = pending_platform(c, self.book_id, fee_id=key)
            require(len(pending) == 1, "该流水未计提应付、已结算或不属于当前账套。")
            row = pending[0]
            order = owned(c, row["order_id"], self.book_id)
            require(not order["issue"] and valid_cost(c, order), "费用发生变化，请先核实差异。")
            require(
                item.get("debit") == row["payable"]
                and (not row["party_id"] or item.get("party_id") == row["party_id"]),
                "请使用原计提凭证的应付科目和往来单位。",
            )
            voucher = pair(c, row, item, kind)
        elif kind in DRIVER_KINDS:
            row=driver_candidate(c,kind,key,item)
            voucher=pair(c,row,item,kind)
        else:
            row = owned(c, key, self.book_id)
            if row["channel"] == "yunda":
                require_ordinary(c, [f"yunda:{row['provider_account']}:{row['downstream']}"])
            require(not source_differences(c, [key], lock=True), "原始运单已变更，请重新核对。")
            require(row["dispatch_status"] == "confirmed", "请先核对发货。")
            require(not row["source_alert"], "请先核实平台原单变更。")
            require(not row["issue"] or (kind=="revenue" and row["issue"]=="费用明细发生变化"), "请先处理原单差异。")
            assigned = row["customer_party_id" if kind=="revenue" else "cost_party_id"]
            require(not assigned or item.get("party_id")==assigned, "往来单位与已核定的结算对象不一致。")
            if kind == "cost":
                require(valid_cost(c, row), "请重新核实成本。")
                charges = [x for x in selected(c, row, lock=True) if x["selected_order"] == key]
                row["cross_month"] = any(str(x["business_date"])[:7] != str(row["open_date"])[:7] for x in charges)
            row["amount"] = row[kind]
            row["open_date"] = row[kind+"_date"] or row["open_date"]
            require(row["amount"] is not None and row["amount"] > 0, "未确认或为零的金额不能生成凭证。")
            voucher = pair(c, row, item, kind)
        require(not self._period_is_closed(c, str(voucher["posting_date"])[:7]), "入账期间已经结账。")
        require(row["revision"] == item.get("revision"), "来源已变化，请刷新后复核。")
        self._require_not_before_start(c, voucher)
        self._require_known_accounts(c, voucher)
        return row, voucher

    def _prepare(self, c, data):
        kind = data.get("kind")
        items = data.get("items")
        require(kind in KINDS and isinstance(items, list) and 0 < len(items) <= 500, "请选择 1 至 500 笔同类业务。")
        require(
            all(isinstance(x, dict) and x.get("id") for x in items)
            and len({positive(x["id"]) for x in items}) == len(items),
            "来源重复或缺失。",
        )
        if kind == "xinxiang":
            require(len(items) == 1, "请逐张核对新湘结账单。")
        if kind == "revenue":
            validate_receipt_accounts(c, {positive(item["id"]):item.get("debit") for item in items})
        group = data.get("group_by") or ("day" if data.get("merge") else "individual")
        transport = kind in ("revenue","cost","revenue_delta","cost_delta")
        require(group in ("day","individual") or (transport and group == "party"), "制证分组无效。")
        groups = {}
        result = []
        for item in sorted(items, key=lambda x: positive(x["id"])):
            row, v = self._candidate(c, kind, item)
            day = str(v["posting_date"])
            v["posting_date"] = day
            separate = (
                group == "individual"
                or kind == "cash"
                and any((row.get("statement_id"), row["entry"].get("cod_channel"), row["entry"].get("trade_ref")))
            )
            group_key = (day, selection_key(kind,row,item) if group == "party" else ())
            current = None if separate else groups.get(group_key)
            if current is None or len(current["voucher"]["lines"])+len(v["lines"])>200:
                current = {"day":day,"kind":kind,"voucher":v,"items":[item],"separate":separate,
                           "merge":not separate,"group_by":group,"rows":[row]}
                result.append(current)
                if not separate:
                    groups[group_key] = current
            else:
                current["items"].append(item)
                current["rows"].append(row)
                current["voucher"]["lines"].extend(v["lines"])
        for part in result:
            v = part["voucher"]
            for i, line in enumerate(v["lines"], 1):
                line["line_no"] = i
            if len(part["items"]) > 1:
                v["summary"] = f"{KINDS[kind]}合并 {len(part['items'])} 笔"
            require(sum(x["debit"] - x["credit"] for x in v["lines"]) == 0, "借贷不平衡。")
            versions = [row["order_revision"] for row in part["rows"] if "order_revision" in row]
            part["digest"] = request_sha256(kind, str(self.book_id), [v, part["items"], versions])
        return result

    def preview_import(self, data):
        def read(c):
            parts = self._prepare(c, data)
            for p in parts:
                del p["rows"]
            return json.loads(json_text(parts))

        return self._read(read)

    def commit_import(self, data, *, actor, request_id):
        def work(c):
            parts = self._prepare(c, data)
            require(len(parts) == 1 and parts[0]["digest"] == data.get("digest"), "请重新预览并逐张确认。")
            part = parts[0]
            v = part["voucher"]
            kind = part["kind"]
            if kind == "cash" and len(part["rows"]) > 1:
                v["voucher_type"] = "business_doc"
            vid = self._insert_draft(c, v, request_id, actor, ref_type="import", ref_id=request_id)
            result = self._submit_in_tx(c, vid, actor)
            c.execute(
                "INSERT INTO finance_import_jobs(voucher_id,digest,actor) VALUES(%s,%s,%s)",
                (vid, part["digest"], actor.actor_id),
            )
            source_line = 1
            for row in part["rows"]:
                if kind == "xinxiang":
                    # Multiple confirmed adjustments may share one immutable statement.
                    source_id, revision = xinxiang_posting.bind(c, row, vid), 1
                else:
                    source_id, revision = row["id"], row["revision"]
                    bind_driver_source(c, kind, source_id)
                c.execute(
                    "INSERT INTO finance_voucher_sources(book_id,voucher_id,line_no,kind,source_id,amount,source_revision)"
                    " VALUES(%s,%s,%s,%s,%s,%s,%s)",
                    (self.book_id, vid, source_line, kind, source_id, row.get("signed_delta",row["amount"]), revision),
                )
                source_line += len(row.get("allocated") or [None]) + 1
                if kind == "cash" and len(part["rows"]) == 1:
                    record_cod(c, vid, row["entry"])
                    if row["statement_id"]:
                        c.execute(
                            "SELECT id FROM finance_gl_entries WHERE voucher_id=%s AND account_code=%s AND is_cancelled=0",
                            (vid, row["account_code"]),
                        )
                        gl = fetchall(c)
                        require(len(gl) == 1, "资金分录不能唯一匹配。")
                        amount = row["amount"] if row["direction"] == "in" else -row["amount"]
                        self._insert_reconciliation(
                            c, row["account_code"], "generated", amount, [row["statement_id"]], [gl[0]["id"]], actor
                        )
            return {"id": vid, "voucher_no": result["voucher_no"], "status": "submitted", "reviewed": False}

        return self._write(
            request_id=request_id,
            action="import.commit",
            target_type="import",
            target_id="source",
            payload=data,
            actor=actor,
            work=work,
        )
