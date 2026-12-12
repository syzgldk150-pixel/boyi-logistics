"""固定资产的查询：卡片列表、本月应提折旧、折旧统计表、明细账、与总账对账（财务第④期，2026-12-10）.

本月折旧：已生成的取生成数，没生成的按卡片算（标“未生成”）；期末累计折旧、净值都含本月。
对账：月末在账卡片的原值合计对 1601 余额，累计折旧合计对累计折旧科目（1602 及下级）余额；
不平时结账检查“其他异常”组提醒（不拦）。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from shared.finance.assets.calc import (
    METHODS,
    ZERO,
    accumulated_through,
    add_months,
    dep_start,
    in_books,
    is_original_card,
    month_amount,
    months_between,
    residual_value,
)
from shared.finance.assets.cards import ACCUM_ROOT, CHANGE_TYPES, FIXED_ASSET_ACCOUNT
from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceValidationError
from shared.finance.gl.vouchers import amount_text
from shared.finance.models import month_bounds, parse_month

Key = tuple[str, str | None, str | None, int | None]


def _text(value: Decimal) -> str:
    return amount_text(value) or "0.0000"


def original_at(asset: dict[str, Any], changes: list[dict[str, Any]], month: str) -> Decimal:
    """原值 as of ``month`` end: the card's value less 原值调整 made after that month."""

    value = Decimal(asset["original_value"])
    for change in changes:
        if change["change_type"] == "value" and change["period_month"] > month:
            value -= Decimal(change["after"]["original_value"]) - Decimal(change["before"]["original_value"])
    return value


def effective_card(asset, changes, month):
    """Undo only later changes for the selected period, without rewriting the live card."""
    result = dict(asset)
    for change in reversed(changes):
        if change["period_month"] <= month:
            continue
        fields = {"value": ("original_value",),
                  "params": ("method", "months", "residual_rate", "expense_account", "accum_account"),
                  "transfer": ("category_id", "department", "user_name", "location")}
        for field in fields.get(change["change_type"], ()):
            value = change["before"][field]
            result[field] = Decimal(value) if field in ("original_value", "residual_rate") else value
    return result


def on_books_at_end(asset: dict[str, Any], month: str) -> bool:
    return month >= asset["entry_month"] and not (asset["status"] == "disposed" and asset["disposed_month"] and asset["disposed_month"] <= month)


class AssetReportsMixin:
    # ---------- per-month figures ----------
    def _asset_month(self, asset: dict[str, Any], changes: list[dict[str, Any]], records: dict[str, Decimal], month: str) -> dict[str, Any]:
        asset = effective_card(asset, changes, month)
        before_month = {m: v for m, v in records.items() if m != month}
        should = month_amount(asset, month, before_month)
        generated = records.get(month, ZERO)
        this_month = generated if month in records and generated == should else should
        original = Decimal(asset["original_value"])
        accumulated_start = Decimal(asset["opening_accumulated"]) + sum((v for m, v in records.items() if m < month), ZERO)
        accumulated_end = accumulated_start + this_month
        year_prefix = month[:4]
        ytd = sum((v for m, v in records.items() if m.startswith(year_prefix) and m < month), ZERO) + this_month
        first = dep_start(asset["start_date"])
        used = max(0, min(int(asset["months"]), months_between(first, month) + 1)) if month >= first else 0
        return {"original_value": _text(original), "accumulated_start": _text(accumulated_start), "this_month": _text(this_month),
                "generated": month in records and generated == should, "pending": _text(should - generated),
                "accumulated_end": _text(accumulated_end), "net_value": _text(original - accumulated_end), "year_to_date": _text(ytd),
                "months_used": used, "residual_value": _text(residual_value(original, Decimal(asset["residual_rate"])))}

    @staticmethod
    def _card_view(asset: dict[str, Any]) -> dict[str, Any]:
        return {"id": asset["id"], "code": asset["code"], "name": asset["name"], "category_id": asset["category_id"],
                "category_name": asset["category_name"], "category_code": asset["category_code"], "spec": asset["spec"],
                "quantity": asset["quantity"], "department": asset["department"], "user_name": asset["user_name"],
                "location": asset["location"], "start_date": asset["start_date"].isoformat(), "entry_month": asset["entry_month"],
                "method": asset["method"], "method_text": METHODS[asset["method"]], "original_value": _text(asset["original_value"]),
                "months": asset["months"], "residual_rate": f"{asset['residual_rate']:.2f}",
                "opening_accumulated": _text(asset["opening_accumulated"]), "expense_account": asset["expense_account"],
                "accum_account": asset["accum_account"], "purchase_recorded": asset["purchase_recorded"], "note": asset["note"],
                "status": asset["status"], "disposed_month": asset["disposed_month"], "revision": asset["revision"],
                "is_original": is_original_card(asset), "updated_by": asset["updated_by"]}

    def _asset_detail(self, cursor: Any, asset_id: int) -> dict[str, Any]:
        asset = self._asset_row(cursor, asset_id)
        changes = self._asset_changes(cursor, asset_id)
        view = self._card_view(asset)
        view["fresh"] = self._asset_fresh(cursor, asset_id)
        view["changes"] = [self._change_view(change, asset) for change in changes]
        latest = changes[-1] if changes else None
        view["can_undo"] = bool(latest and latest["change_type"] != "add"
                                and not (latest["voucher_valid"] and latest["voucher_reviewed_at"]))
        view["latest_change_id"] = int(latest["id"]) if latest else None
        return view

    def get_asset(self, asset_id: int) -> dict[str, Any]:
        return self._read(lambda cursor: self._asset_detail(cursor, int(asset_id)))

    def list_assets(self, month: Any, *, include_disposed: bool = False, query: Any = None) -> dict[str, Any]:
        """卡片列表（某月）：录入月不晚于该月；默认只列在用的和本月清理的."""

        month = parse_month(month)
        text = str(query or "").strip()[:64]

        def work(cursor: Any) -> dict[str, Any]:
            assets = self._asset_rows(cursor)
            records = self._depreciation_records(cursor)
            changes_by_asset: dict[int, list[dict[str, Any]]] = {}
            for change in self._asset_changes(cursor):
                changes_by_asset.setdefault(int(change["asset_id"]), []).append(change)
            cursor.execute("SELECT id,code,name FROM finance_asset_categories")
            categories = {row["id"]: row for row in fetchall(cursor)}
            rows = []
            totals = {key: ZERO for key in ("original_value", "this_month", "accumulated_end", "net_value", "year_to_date")}
            for asset in assets.values():
                if asset["entry_month"] > month:
                    continue
                asset = effective_card(asset, changes_by_asset.get(asset["id"], []), month)
                category = categories.get(asset["category_id"])
                if not category:
                    raise FinanceValidationError("找不到资产的历史类别，请检查类别档案。")
                asset.update(category_code=category["code"], category_name=category["name"])
                disposed_before = asset["status"] == "disposed" and asset["disposed_month"] < month
                if disposed_before and not include_disposed:
                    continue
                if text and text not in f"{asset['code']} {asset['name']} {asset['department']} {asset['user_name']} {asset['spec']}":
                    continue
                view = self._card_view(asset)
                if disposed_before:
                    figures = self._asset_month(asset, changes_by_asset.get(asset["id"], []), records.get(asset["id"], {}),
                                                asset["disposed_month"])
                    figures.update({"this_month": "0.0000", "generated": True, "pending": "0.0000", "year_to_date": "0.0000"})
                else:
                    figures = self._asset_month(asset, changes_by_asset.get(asset["id"], []), records.get(asset["id"], {}), month)
                view.update(figures)
                view["status_text"] = "已清理" if asset["status"] == "disposed" and asset["disposed_month"] <= month else "在用"
                rows.append(view)
                if not disposed_before:
                    for key in totals:
                        totals[key] += Decimal(figures[key])
            return {"month": month, "rows": rows, "totals": {k: _text(v) for k, v in totals.items()}}

        return self._read(work)

    # ---------- 计提折旧（期末结转用） ----------
    def _depreciation_due(self, cursor: Any, month: str, *, lock: str = "") -> dict[str, Any]:
        """本月应提：``lines`` 按（费用科目、累计折旧科目）合计的整月应提，``pending`` 每张卡片还没生成的差额."""

        if lock:
            cursor.execute(f"SELECT id FROM finance_assets ORDER BY id {lock}")
            fetchall(cursor)
        assets = self._asset_rows(cursor)
        records = self._depreciation_records(cursor)
        changes = {}
        for change in self._asset_changes(cursor):
            changes.setdefault(change["asset_id"], []).append(change)
        lines: dict[Key, Decimal] = {}
        pending: dict[int, Decimal] = {}
        problems = []
        for asset in assets.values():
            if not in_books(asset, month):
                continue
            asset = effective_card(asset, changes.get(asset["id"], []), month)
            own = records.get(asset["id"], {})
            should = month_amount(asset, month, {m: v for m, v in own.items() if m != month})
            diff = should - own.get(month, ZERO)
            if diff:
                pending[asset["id"]] = diff
            if should:
                expense = (asset["expense_account"], None, None, None)
                accum = (asset["accum_account"], None, None, None)
                lines[expense] = lines.get(expense, ZERO) + should
                lines[accum] = lines.get(accum, ZERO) - should
            if any(m > month for m in own):
                problems.append(asset["code"])
        return {"lines": lines, "pending": pending, "later_months": problems}

    # ---------- 折旧统计表 ----------
    def depreciation_report(self, month: Any, *, by: str = "category") -> dict[str, Any]:
        if by not in ("category", "asset"):
            raise FinanceValidationError("折旧统计表只能按类别汇总或按卡片列明细。")
        listing = self.list_assets(month)
        keys = ("original_value", "accumulated_start", "this_month", "accumulated_end", "net_value", "year_to_date")
        if by == "asset":
            rows = [{"code": r["code"], "name": r["name"], "category_name": r["category_name"], "department": r["department"],
                     "generated": r["generated"], **{k: r[k] for k in keys}} for r in listing["rows"]]
        else:
            groups: dict[str, dict[str, Any]] = {}
            for r in listing["rows"]:
                group = groups.setdefault(r["category_code"], {"code": r["category_code"], "name": r["category_name"], "count": 0,
                                                               **{k: ZERO for k in keys}})
                group["count"] += 1
                for k in keys:
                    group[k] += Decimal(r[k])
            rows = [{**g, **{k: _text(g[k]) for k in keys}} for _, g in sorted(groups.items())]
        totals = {k: _text(sum((Decimal(r[k]) for r in rows), ZERO)) for k in keys}
        return {"month": listing["month"], "by": by, "rows": rows, "totals": totals}

    # ---------- 固定资产明细账 ----------
    def asset_ledger(self, asset_id: int, month: Any, *, start=None) -> dict[str, Any]:
        """一张卡片从录入到所选月：原值借/贷/余额、累计折旧借/贷/余额、净值."""

        month = parse_month(month)
        start = parse_month(start) if start else None
        if start and start > month:
            raise FinanceValidationError("开始月份不能晚于截止月份。")
        asset_id = int(asset_id)

        def work(cursor: Any) -> dict[str, Any]:
            asset = self._asset_row(cursor, asset_id)
            if asset["entry_month"] > month:
                raise FinanceValidationError("该期间尚未录入这张资产卡片。")
            changes = self._asset_changes(cursor, asset_id)
            records = self._depreciation_records(cursor, asset_id).get(asset_id, {})
            rows: list[dict[str, Any]] = []
            original = ZERO
            accumulated = ZERO

            def add(row_month: str, text: str, od: Decimal, oc: Decimal, ad: Decimal, ac: Decimal, kind: str = "event") -> None:
                nonlocal original, accumulated
                if kind == "event":
                    original += od - oc
                    accumulated += ac - ad
                rows.append({"month": row_month, "kind": kind, "summary": text, "original_debit": _text(od), "original_credit": _text(oc),
                             "original_balance": _text(original), "accum_debit": _text(ad), "accum_credit": _text(ac),
                             "accum_balance": _text(accumulated), "net_value": _text(original - accumulated)})

            add_change = next((c for c in changes if c["change_type"] == "add"), None)
            start_value = Decimal(add_change["after"]["original_value"]) if add_change else original_at(asset, changes, asset["entry_month"])
            add(asset["entry_month"], "录入原始卡片" if is_original_card(asset) else "新增资产", start_value, ZERO, ZERO,
                Decimal(asset["opening_accumulated"]))
            year_totals = {"od": ZERO, "oc": ZERO, "ad": ZERO, "ac": ZERO}
            current = asset["entry_month"]
            last = min(month, asset["disposed_month"]) if asset["status"] == "disposed" and asset["disposed_month"] else month
            while current <= last:
                if current[5:] == "01":
                    year_totals = {k: ZERO for k in year_totals}
                month_totals = {"od": ZERO, "oc": ZERO, "ad": ZERO, "ac": ZERO}
                events = 0
                if current == asset["entry_month"]:
                    month_totals["od"] += start_value
                    month_totals["ac"] += Decimal(asset["opening_accumulated"])
                    events += 1
                if records.get(current):
                    add(current, "计提折旧", ZERO, ZERO, ZERO, records[current])
                    month_totals["ac"] += records[current]
                    events += 1
                for change in changes:
                    if change["period_month"] != current or change["change_type"] not in ("value", "dispose"):
                        continue
                    events += 1
                    if change["change_type"] == "value":
                        delta = Decimal(change["after"]["original_value"]) - Decimal(change["before"]["original_value"])
                        od, oc = (delta, ZERO) if delta > 0 else (ZERO, -delta)
                        add(current, CHANGE_TYPES["value"], od, oc, ZERO, ZERO)
                        month_totals["od"] += od
                        month_totals["oc"] += oc
                    else:
                        add(current, "清理", ZERO, original, accumulated, ZERO)
                        month_totals["oc"] += Decimal(rows[-1]["original_credit"])
                        month_totals["ad"] += Decimal(rows[-1]["accum_debit"])
                for k in year_totals:
                    year_totals[k] += month_totals[k]
                if events:
                    add(current, "本月合计", month_totals["od"], month_totals["oc"], month_totals["ad"], month_totals["ac"], kind="month")
                    add(current, "本年累计", year_totals["od"], year_totals["oc"], year_totals["ad"], year_totals["ac"], kind="year")
                current = add_months(current, 1)
            if start:
                previous = next((r for r in reversed(rows) if r["month"] < start), None)
                rows = [r for r in rows if r["month"] >= start]
                if previous:
                    rows.insert(0, {**previous, "kind":"opening", "summary":"期初余额", "month":start,
                                    "original_debit":"0.0000", "original_credit":"0.0000", "accum_debit":"0.0000", "accum_credit":"0.0000"})
            return {"asset": self._card_view(effective_card(asset, changes, month)), "month": month, "rows": rows}

        return self._read(work)

    # ---------- 对账 ----------
    def _asset_reconcile(self, cursor: Any, month: str) -> dict[str, Any]:
        _, end = month_bounds(month)
        assets = self._asset_rows(cursor)
        records = self._depreciation_records(cursor)
        changes_by_asset: dict[int, list[dict[str, Any]]] = {}
        for change in self._asset_changes(cursor):
            changes_by_asset.setdefault(int(change["asset_id"]), []).append(change)
        card_original = ZERO
        card_accumulated = ZERO
        for asset in assets.values():
            if not on_books_at_end(asset, month):
                continue
            card_original += original_at(asset, changes_by_asset.get(asset["id"], []), month)
            card_accumulated += accumulated_through(asset, month, records.get(asset["id"], {}))
        cursor.execute("SELECT COALESCE(SUM(CASE WHEN account_code=%s THEN debit - credit ELSE 0 END), 0) AS original,"
                       " COALESCE(SUM(CASE WHEN account_code LIKE %s THEN credit - debit ELSE 0 END), 0) AS accumulated"
                       " FROM finance_gl_entries WHERE is_cancelled=0 AND posting_date <= %s",
                       (FIXED_ASSET_ACCOUNT, f"{ACCUM_ROOT}%", end))
        gl = fetchone(cursor)
        gl_original, gl_accumulated = Decimal(gl["original"]), Decimal(gl["accumulated"])
        return {"month": month, "has_assets": bool(assets),
                "rows": [{"label": "资产原值", "card": _text(card_original), "account": "1601 固定资产", "ledger": _text(gl_original),
                          "difference": _text(card_original - gl_original), "balanced": card_original == gl_original},
                         {"label": "累计折旧", "card": _text(card_accumulated), "account": "1602 累计折旧", "ledger": _text(gl_accumulated),
                          "difference": _text(card_accumulated - gl_accumulated), "balanced": card_accumulated == gl_accumulated}],
                "balanced": card_original == gl_original and card_accumulated == gl_accumulated}

    def asset_reconcile(self, month: Any) -> dict[str, Any]:
        month = parse_month(month)
        return self._read(lambda cursor: self._asset_reconcile(cursor, month))

    def _asset_close_checks(self, cursor: Any, month: str) -> list[dict[str, Any]]:
        result = self._asset_reconcile(cursor, month)
        if not result["has_assets"] and all(Decimal(r["ledger"]) == 0 for r in result["rows"]):
            return []
        detail = "；".join(f"{r['label']}卡片 {Decimal(r['card']):,.2f}、总账 {Decimal(r['ledger']):,.2f}" for r in result["rows"]
                          if not r["balanced"])
        return [{"key": "fixed_assets_reconciled", "group": "other", "label": "固定资产与总账对账", "ok": result["balanced"],
                 "blocking": False, "detail": ("不平：" + detail + "（可在“固定资产”页对账查看）") if detail else "平衡"}]
