"""Post only the difference from a ticket's cumulative effective entries."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid5

from shared.finance.books import positive
from shared.finance.business import owned, require, source_differences, valid_cost
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError
from shared.finance.models import parse_date, parse_request_id, parse_month, month_bounds
import json
from uuid import UUID


def active_amount(c, oid, kind):
    c.execute(
        "SELECT s.voucher_id,s.amount,s.line_no FROM finance_voucher_sources s "
        "WHERE s.book_id=%s AND s.kind=%s AND s.active_id=%s FOR UPDATE",
        (c.book_id, kind, oid),
    )
    original = fetchone(c)
    if not original:
        return None
    c.execute(
        "SELECT COALESCE(SUM(a.amount),0) net FROM finance_order_adjustments a "
        "JOIN finance_voucher_sources s ON s.book_id=a.book_id AND s.kind=CAST(CONCAT(a.kind,'_delta') AS BINARY) "
        "AND s.active_id=a.id WHERE a.order_id=%s AND a.kind=%s",
        (oid, kind),
    )
    original["net"] = original["amount"] + fetchone(c)["net"]
    return original


def adjustment(repo, c, row, kind, target, day, reason, actor):
    """Replace unposted proposals only. Confirmed entries are append-only."""
    original = active_amount(c, row["id"], kind)
    if not original:
        return None
    c.execute(
        "UPDATE finance_order_adjustments SET superseded=1 WHERE order_id=%s AND kind=%s "
        "AND superseded=0 AND NOT EXISTS (SELECT 1 FROM finance_voucher_sources s "
        "WHERE s.kind=%s AND s.book_id=%s AND s.active_id=finance_order_adjustments.id)",
        (row["id"], kind, kind + "_delta", c.book_id),
    )
    diff = target - original["net"]
    if not diff:
        return None
    require(reason, "已入账的单据请填写本次调整依据。")
    date = parse_date(day, "差额入账日")
    repo._lock_open_period(c, str(date)[:7])
    c.execute("SELECT posting_date FROM finance_vouchers WHERE id=%s", (original["voucher_id"],))
    require(date >= fetchone(c)["posting_date"], "差额入账日不能早于原凭证。")
    c.execute(
        "INSERT INTO finance_order_adjustments(order_id,kind,posting_date,original_voucher,amount,target,"
        "revision,reason,actor) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (row["id"], kind, date, original["voucher_id"], diff, target, row["revision"] + 1, reason, actor.actor_id),
    )
    return {
        "id": c.lastrowid,
        "kind": kind + "_delta",
        "amount": format(diff, "f"),
        "revision": row["revision"] + 1,
        "order_id": row["id"],
        "posting_date": date.isoformat(),
    }


def delta_candidate(c, kind, key):
    field = kind.removesuffix("_delta")
    c.execute(
        "SELECT * FROM finance_order_adjustments WHERE id=%s AND kind=%s AND superseded=0 FOR UPDATE", (key, field)
    )
    change = fetchone(c)
    require(change, "差额已更新，请重新预览。")
    row = owned(c, change["order_id"], c.book_id)
    require(
        row["dispatch_status"] == "confirmed"
        and not row["source_alert"]
        and not source_differences(c, [row["id"]], lock=True),
        "请核对原单及发货确认状态。",
    )
    if field == "cost":
        require(valid_cost(c, row) and not row["issue"], "成本有变动，请先核对费用。")
    original = active_amount(c, row["id"], field)
    require(
        original
        and original["voucher_id"] == change["original_voucher"]
        and row[field] == change["target"] == original["net"] + change["amount"],
        "原凭证或累计差额已改变，请重新核算。",
    )
    c.execute(
        "SELECT line_no,account_code,party_id,site_code,business_line,project_id "
        "FROM finance_voucher_lines WHERE voucher_id=%s AND line_no IN (%s,%s) ORDER BY line_no",
        (original["voucher_id"], original["line_no"], original["line_no"] + 1),
    )
    lines = fetchall(c)
    require(len(lines) == 2, "原分录不完整，无法生成差额。")
    opts = {
        **lines[0],
        "party_id": lines[0]["party_id"] or lines[1]["party_id"],
        "debit": lines[0]["account_code"],
        "credit": lines[1]["account_code"],
    }
    return (
        {
            **row,
            "id": key,
            "order_id": row["id"],
            "revision": change["revision"],
            "open_date": change["posting_date"],
            "amount": abs(change["amount"]),
            "signed_delta": change["amount"],
            "refund": change["amount"] < 0,
            "origin_voucher": change["original_voucher"],
            "delta_party": opts["party_id"],
            "order_revision": row["revision"],
        },
        opts,
    )


def guard_adjustment_reversal(c, voucher_id):
    c.execute(
        "SELECT 1 FROM finance_order_adjustments a JOIN finance_voucher_sources s "
        "ON s.book_id=a.book_id AND s.kind=CAST(CONCAT(a.kind,'_delta') AS BINARY) AND s.active_id=a.id "
        "WHERE a.original_voucher=%s LIMIT 1",
        (voucher_id,),
    )
    require(not fetchone(c), "已有单票差额入账，请先更正差额凭证。")
    c.execute(
        "SELECT a.id FROM finance_order_adjustments a JOIN finance_voucher_sources s "
        "ON s.book_id=a.book_id AND s.kind=CAST(CONCAT(a.kind,'_delta') AS BINARY) AND s.active_id=a.id "
        "JOIN finance_order_adjustments newer ON newer.order_id=a.order_id AND newer.kind=a.kind "
        "AND newer.id>a.id AND newer.superseded=0 WHERE s.voucher_id=%s LIMIT 1",
        (voucher_id,),
    )
    require(not fetchone(c), "有后续差额，请先按时间倒序更正。")
    c.execute(
        "UPDATE finance_order_adjustments SET superseded=1 WHERE original_voucher=%s AND superseded=0", (voucher_id,)
    )


def selection_key(kind, row, item):
    if kind.startswith("revenue"):
        value = row.get("customer_party_id") or row.get("delta_party") or item.get("party_id")
        require(value, "请逐票指定结算客户。")
        return ("customer", positive(value))
    if row["channel"] == "line":
        value = row.get("carrier") or row.get("cost_party_id") or row.get("delta_party") or item.get("party_id")
        require(value, "请指定专线承运商。")
        return ("line", str(value))
    require(row["provider_account"], "请先核实平台业务账号。")
    return (row["channel"], row["provider_account"])


class OrderPostingMixin:
    def pending_adjustments(self, month):
        start, end = month_bounds(parse_month(month))

        def read(c):
            c.execute(
                "SELECT a.*,o.own_no,o.customer,o.channel,o.provider_account,v.voucher_no "
                "FROM finance_order_adjustments a JOIN finance_business_orders o "
                "ON o.id=a.order_id AND o.book_id=a.book_id JOIN finance_vouchers v ON v.id=a.original_voucher "
                "WHERE a.superseded=0 AND a.posting_date BETWEEN %s AND %s AND NOT EXISTS ("
                "SELECT 1 FROM finance_voucher_sources s WHERE s.kind=CAST(CONCAT(a.kind,'_delta') AS BINARY) "
                "AND s.active_id=a.id AND s.book_id=a.book_id) ORDER BY a.posting_date,a.id",
                (start, end),
            )
            return json.loads(json_text(fetchall(c)))

        return self._read(read)

    def import_results(self, request_id, digests):
        batch_id = UUID(parse_request_id(request_id))
        require(
            isinstance(digests, list)
            and 1 <= len(digests) <= 500
            and all(isinstance(d, str) and len(d) == 64 for d in digests),
            "无效的预览清单。",
        )

        def read(c):
            keys = {str(uuid5(batch_id, d)): d for d in digests}
            marks = ",".join(["%s"] * len(keys))
            c.execute(
                "SELECT request_id,result_json FROM finance_events WHERE actor_id=%s "
                f"AND action='import.commit' AND request_id IN ({marks})",
                (self.principal.actor_id, *keys),
            )
            return {keys[r["request_id"]]: json.loads(r["result_json"]) for r in fetchall(c)}

        return self._read(read)

    def commit_imports(self, data, *, actor, request_id):
        """One transaction per previewed voucher, plus stable per-part request keys."""
        batch_id = UUID(parse_request_id(request_id))
        parts = data.get("parts")
        require(
            isinstance(parts, list)
            and 1 <= len(parts) <= 500
            and all(
                isinstance(p, dict)
                and isinstance(p.get("digest"), str)
                and len(p["digest"]) == 64
                and isinstance(p.get("items"), list)
                for p in parts
            ),
            "请选择本次预览的凭证。",
        )
        require(
            sum(len(p["items"]) for p in parts) <= 500 and len({p["digest"] for p in parts}) == len(parts),
            "请按最多 500 笔同类来源分批确认。",
        )
        kinds = {p.get("kind") for p in parts}
        require(
            len(kinds) == 1 and kinds.issubset({"revenue", "cost", "revenue_delta", "cost_delta"}),
            "请分开确认收入、成本或差额凭证。",
        )
        results = []
        for part in parts:
            key = str(uuid5(batch_id, part["digest"]))
            try:
                result = self.commit_import(part, actor=actor, request_id=key)
                results.append({"digest": part["digest"], "ok": True, **result})
            except FinanceError as exc:
                results.append({"digest": part["digest"], "ok": False, "error": exc.message, "code": exc.code})
        return {"results": results, "batch_id": str(batch_id)}
