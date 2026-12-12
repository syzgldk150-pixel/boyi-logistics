"""Direct method, with auditable per-entry splits for ambiguous cash movements."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import json

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.gl.period_sql import MOVEMENT
from shared.finance.models import CASH_FLOW_CATEGORIES, month_bounds, parse_amount, parse_month, optional_text

FUNDS = ("cash", "bank", "fund", "transit")
LABELS = dict(zip(CASH_FLOW_CATEGORIES, ("经营活动", "投资活动", "筹资活动")))
ZERO = Decimal(0)


def text(value):
    return f"{value:.4f}"


def classify(entries):
    """Cash debit and credit are independent. Never apportion the net by weights."""
    funds = [r for r in entries if r["account_type"] in FUNDS]
    counters = [r for r in entries if r["account_type"] not in FUNDS]
    if not counters:
        return {r["id"]: [("transfer", abs(r["net"]), "内部划转")] for r in funds}
    splits = {}
    for sign in (1, -1):
        side = [r for r in funds if sign * r["net"] > 0]
        if not side:
            continue
        other = [r for r in counters if sign * r["net"] < 0]
        total = sum(abs(r["net"]) for r in side)
        labels = {r["category"] for r in other}
        if total == sum(abs(r["net"]) for r in other) and None not in labels:
            if len(side) == 1:
                splits[side[0]["id"]] = [(r["category"], abs(r["net"]), r["counter"]) for r in other]
            elif len(labels) == 1:
                for r in side:
                    splits[r["id"]] = [(other[0]["category"], abs(r["net"]), "同类对方科目")]
        elif (
            len(side) == len(funds)
            and len(labels) == 1
            and None not in labels
            and {r["category"] for r in counters} == labels
        ):
            for r in side:
                splits[r["id"]] = [(other[0]["category"], abs(r["net"]), "同类对方科目")]
    # A mixed transfer plus external transaction must be decided together.
    if len(splits) != len(funds):
        return {}
    return splits


def parse_parts(raw, amounts):
    if not isinstance(raw, list) or not raw or len(raw) > 1000:
        raise FinanceValidationError("请提交完整的现金流分配明细。")
    parts = defaultdict(list)
    internal = ZERO
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"entry_id", "category", "amount"}:
            raise FinanceValidationError("现金流分配字段不正确。")
        key, cat = item["entry_id"], item["category"]
        if type(key) is not int or key not in amounts or cat not in (*CASH_FLOW_CATEGORIES, "transfer"):
            raise FinanceValidationError("资金分录或现金流类别无效。")
        amount = parse_amount(item["amount"], "分配金额")
        if amount <= 0:
            raise FinanceValidationError("分配金额必须大于零。")
        if cat == "transfer":
            internal += amount if amounts[key] > 0 else -amount
        parts[key].append((cat, amount, "人工确认"))
    if internal or any(sum(n for _, n, _ in parts[k]) != abs(v) for k, v in amounts.items()):
        raise FinanceValidationError("每行分配合计须等于原金额，内部划转的收付必须相等。")
    return parts


class FlowMixin:
    def cash_flow(self, month):
        return self._read(lambda c: self._flow_report(c, parse_month(month)))

    def _flow_report(self, cursor, month, only=None, *, through=None):
        start, end = month_bounds(month)
        if through is not None:
            end = min(end, through)
        where = " AND g.voucher_id=%s" if only else ""
        cursor.execute(
            "SELECT g.id,g.voucher_id,g.source_line_id,g.posting_date,g.account_code,g.summary,g.debit-g.credit AS net,"
            " a.account_type,a.cash_flow_category AS category,CONCAT(a.code,' ',a.name) AS counter,v.voucher_no"
            " FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id JOIN finance_accounts a ON a.code=g.account_code"
            f" WHERE g.is_cancelled=0 AND {MOVEMENT} AND g.posting_date BETWEEN %s AND %s{where}"
            " ORDER BY g.voucher_id,g.id",
            (start, end, only) if only else (start, end),
        )
        vouchers = defaultdict(list)
        for line in fetchall(cursor):
            vouchers[line["voucher_id"]].append(line)
        cursor.execute(
            "SELECT * FROM finance_flow_allocations WHERE period_month=%s"
            + (" AND voucher_id=%s" if only else "")
            + " ORDER BY id",
            (month, only) if only else (month,),
        )
        versions = {r["voucher_id"]: r for r in fetchall(cursor)}
        totals = {k: dict(inflow=ZERO, outflow=ZERO) for k in LABELS}
        details = defaultdict(lambda: ZERO)
        net = pending = ZERO
        records = []
        for vid, lines in vouchers.items():
            money = [r for r in lines if r["account_type"] in FUNDS]
            if not money:
                continue
            groups = defaultdict(list)
            for r in lines:
                groups[r["source_line_id"]].append(r)
            if any(sum(r["net"] for r in group) for group in groups.values()):
                groups = {None: lines}
            auto = {}
            for group in groups.values():
                auto.update(classify(group))
            amounts = {r["id"]: r["net"] for r in money if r["id"] not in auto}
            fingerprint = self._digest(
                [(r["id"], r["account_code"], text(r["net"]), r["category"], r["source_line_id"]) for r in lines]
            )
            version = versions.get(vid)
            if version and version["fingerprint"] != fingerprint:
                version = None
            state = version["state"] if version else "pending"
            manual = {}
            if version and amounts:
                raw = version["parts"]
                manual = parse_parts(json.loads(raw) if isinstance(raw, str) else raw, amounts)
            for r in money:
                key = r["id"]
                direction = "inflow" if r["net"] > 0 else "outflow"
                net += r["net"]
                status = "auto" if key in auto else state
                parts = auto.get(key, manual.get(key, []))
                if status in ("approved", "auto"):
                    for cat, n, account in parts:
                        if cat == "transfer":
                            continue
                        totals[cat][direction] += n
                        details[cat, account] += n if direction == "inflow" else -n
                else:
                    pending += abs(r["net"])
                records.append(
                    dict(
                        entry_id=key,
                        voucher_id=vid,
                        voucher_no=r["voucher_no"],
                        date=str(r["posting_date"]),
                        account=r["counter"],
                        summary=r["summary"],
                        direction=direction,
                        amount=text(abs(r["net"])),
                        status=status,
                        version=version["id"] if version else 0,
                        fingerprint=fingerprint,
                        reason=version["reason"] if version else "",
                        basis=[p["counter"] for p in lines if p["account_type"] not in FUNDS],
                        parts=[dict(category=k, amount=text(a), basis=b) for k, a, b in parts],
                    )
                )
        rows = []
        for cat, name in LABELS.items():
            t = totals[cat]
            rows.append(
                dict(
                    category=cat,
                    label=name,
                    inflow=text(t["inflow"]),
                    outflow=text(t["outflow"]),
                    net=text(t["inflow"] - t["outflow"]),
                    details=[dict(account=a, amount=text(v)) for (c, a), v in details.items() if cat == c],
                )
            )
        change = sum(t["inflow"] - t["outflow"] for t in totals.values())
        outstanding = [r for r in records if r["status"] not in ("approved", "auto")]
        return dict(
            month=month,
            rows=rows,
            net_change=text(change),
            fund_balance_change=text(net),
            balanced=not outstanding and change == net,
            complete=not outstanding and change == net,
            entries=records,
            pending_count=len(outstanding),
            pending_amount=text(pending),
        )

    def allocate_flow(self, payload, *, request_id, actor, review_id=None):
        if not isinstance(payload, dict) or set(payload) - {
            "voucher_id",
            "month",
            "parts",
            "reason",
            "action",
            "version",
            "fingerprint",
        }:
            raise FinanceValidationError("现金流分配内容无效。")
        month = parse_month(payload.get("month"))
        vid = payload.get("voucher_id")
        if type(vid) is not int or vid <= 0:
            raise FinanceValidationError("请选择有效凭证。")
        action = payload.get("action", "submit")
        review = review_id is not None
        if action not in (("approve", "return", "revoke") if review else ("submit", "confirm")):
            raise FinanceValidationError("请选择有效的现金流操作。")
        if (review or action == "confirm") and not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "只有超级管理员可以确认现金流。", http_status=403)
        reason = optional_text(payload.get("reason"), "依据", 255)
        if not reason:
            raise FinanceValidationError("请填入分配或复核依据。")

        def work(cursor):
            self._lock_open_period(cursor, month, exclusive=True)
            rows = [r for r in self._flow_report(cursor, month, vid)["entries"] if r["status"] != "auto"]
            if (
                not rows
                or rows[0]["fingerprint"] != payload.get("fingerprint")
                or rows[0]["version"] != payload.get("version")
                or (review and rows[0]["version"] != review_id)
            ):
                raise FinanceError("FLOW_CHANGED", "凭证或现金流分配已变更，请重新查询。")
            required = {"revoke": ("approved",), "return": ("submitted",), "approve": ("submitted",)}.get(
                action, ("pending", "returned", "revoked")
            )
            if rows[0]["status"] not in required:
                raise FinanceError("FLOW_STATE", "当前确认状态不允许该操作。")
            raw = payload.get("parts")
            if review:
                raw = [
                    dict(entry_id=r["entry_id"], category=p["category"], amount=p["amount"])
                    for r in rows
                    for p in r["parts"]
                ]
            parse_parts(
                raw, {r["entry_id"]: Decimal(r["amount"]) * (1 if r["direction"] == "inflow" else -1) for r in rows}
            )
            status = {
                "revoke": "revoked",
                "approve": "approved",
                "confirm": "approved",
                "submit": "submitted",
                "return": "returned",
            }[action]
            cursor.execute(
                "INSERT INTO finance_flow_allocations(voucher_id,period_month,fingerprint,state,parts,reason,actor)"
                " VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (vid, month, rows[0]["fingerprint"], status, json_text(raw), reason, actor.label),
            )
            return {"id": int(cursor.lastrowid), "state": status}

        return self._write(
            request_id=request_id,
            action="cashflow." + action,
            target_type="voucher",
            target_id=vid,
            payload={**payload, "review_id": review_id},
            actor=actor,
            work=work,
        )
