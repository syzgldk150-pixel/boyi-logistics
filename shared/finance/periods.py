"""Month-end close (P5): server-side checks, closing vouchers, balance snapshot, reopen.

Close (super administrator, one transaction): lock the period → recompute
every check (any blocking failure refuses with the details; since 财务第②期
the 损益 accounts, and in December 本年利润, must already be transferred to
zero by vouchers made on the 期末结转 tab — closing makes no voucher) → snapshot every account's opening, debit, credit and closing → read the
snapshot back against the GL → mark the period closed. A closed period
refuses every GL write. Reopen cancels only the closing vouchers the old
automatic close made (``ref_type='period_close'``), keeps the old snapshot marked ``reopened`` and bumps the version.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

from shared.finance.gl.period_sql import totals_sql
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.close_checks import CHECK_GROUPS
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import FinanceActor, month_bounds, optional_text, parse_month, parse_request_id

ZERO = Decimal("0")


def _previous_month(month: str) -> str:
    year, number = int(month[:4]), int(month[5:])
    return f"{year - (number == 1):04d}-{(number - 2) % 12 + 1:02d}"


def _check(key: str, label: str, ok: bool, detail: str = "", *, blocking: bool = True) -> dict[str, Any]:
    # 财务第②期：原有检查归“其他异常”组，资产/期末结转/往来/费用组见 close_checks.py。
    return {"key": key, "group": "other", "label": label, "ok": bool(ok), "blocking": blocking, "detail": detail}


def _groups(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """好会计结账页的分组：每组“共有 N 项类目，其中 M 项有风险”，拦结账的项单独计数。"""

    result = []
    for key, label in CHECK_GROUPS:
        items = [c for c in checks if c["group"] == key]
        result.append({"key": key, "label": label, "total": len(items), "risks": sum(not c["ok"] for c in items),
                       "blocking": sum(not c["ok"] and c["blocking"] for c in items), "items": items})
    return result


class PeriodCloseMixin:
    def _period_checks(self, cursor: Any, month: str) -> list[dict[str, Any]]:
        start, end = month_bounds(month)
        settings = self._load_settings(cursor)
        checks = []
        start_month = settings["start_month"]
        if not start_month or month < start_month:
            checks.append(_check("start_month", "月份不早于总账启用月", False, f"启用月：{start_month or '未设定'}"))
            return checks
        if month > start_month:
            previous = _previous_month(month)
            cursor.execute("SELECT status FROM finance_periods WHERE period_month=%s", (previous,))
            row = fetchone(cursor)
            checks.append(_check("previous_closed", "上月已封账", bool(row and row["status"] == "closed"), f"{previous}"))
        # 1. every enabled source with a fund account is fully covered by complete batches.
        cursor.execute("SELECT id, display_name, fund_account FROM finance_sources WHERE is_enabled=1 AND fund_account IS NOT NULL"
                       " AND kind<>'import'")
        sources = fetchall(cursor)
        missing = []
        for source in sources:
            cursor.execute(
                "SELECT period_start, period_end, declares_json FROM finance_source_batches WHERE source_id=%s AND status='accepted'"
                " AND period_start <= %s AND period_end >= %s ORDER BY period_start", (source["id"], end, start),
            )
            covered_to = start - dt.timedelta(days=1)
            for batch in fetchall(cursor):
                declares = batch["declares_json"]
                declares = json.loads(declares) if isinstance(declares, (str, bytes)) else declares
                if not declares.get("complete_period") or batch["period_start"] > covered_to + dt.timedelta(days=1):
                    break
                covered_to = max(covered_to, batch["period_end"])
            if covered_to < end:
                missing.append(source["display_name"])
        checks.append(_check("sources_complete", "每个来源本月都有声明完整的批次覆盖", not missing,
                             "未覆盖：" + "、".join(missing) if missing else f"{len(sources)} 个来源"))
        # 2. 财务第③期：资金账户有没核对的对账单行或日记账（只提醒，余额调节表说明差异）。
        statement_left, journal_left = self._unreconciled_counts(cursor, end)
        if statement_left or journal_left:
            checks.append(_check("cash_reconciled", "资金账户的对账单与日记账已全部核对", False,
                                 f"对账单未核对 {statement_left} 笔、日记账未核对 {journal_left} 笔（可在“银行对账”处理）",
                                 blocking=False))

        def balance(code: str) -> Decimal:
            cursor.execute("SELECT COALESCE(SUM(debit - credit), 0) AS net FROM finance_gl_entries WHERE is_cancelled=0"
                           " AND account_code=%s AND posting_date <= %s", (code, end))
            return Decimal(fetchone(cursor)["net"])

        suspense = balance(settings["suspense_account"])
        checks.append(_check("suspense_zero", "暂记科目余额为 0", suspense == 0, f"余额 {abs(suspense):.2f}" if suspense else ""))
        transit = balance(settings["transit_account"])
        checks.append(_check("transit_zero", "资金在途余额为 0", transit == 0, f"余额 {abs(transit):.2f}" if transit else ""))
        cursor.execute("SELECT COUNT(*) AS n FROM finance_vouchers WHERE status='draft' AND period_month=%s", (month,))
        drafts = int(fetchone(cursor)["n"])
        checks.append(_check("no_drafts", "没有草稿凭证", drafts == 0, f"草稿 {drafts} 张" if drafts else ""))
        # 财务第①期（2026-12-05 用户定）：封账前当月凭证必须全部审核；期初试算平衡；断号只提示。
        cursor.execute("SELECT COUNT(*) AS n FROM finance_vouchers WHERE status='submitted' AND reviewed_at IS NULL"
                       " AND period_month=%s", (month,))
        unreviewed = int(fetchone(cursor)["n"])
        checks.append(_check("all_reviewed", "本月凭证已全部审核", unreviewed == 0, f"未审核 {unreviewed} 张" if unreviewed else ""))
        if month == start_month:
            ok, detail = self._opening_check(cursor)
            checks.append(_check("opening_balanced", "期初余额试算平衡", ok, detail))
        gaps = self._voucher_gaps(cursor, month)
        if gaps:
            checks.append(_check("voucher_gaps", "凭证号有断号（可在凭证页整理断号）", False,
                                 "、".join(gaps[:5]) + (f" 等 {len(gaps)} 个" if len(gaps) > 5 else ""), blocking=False))
        flow = self._flow_report(cursor, month)
        pending = list(dict.fromkeys(r["voucher_no"] for r in flow["entries"] if r["status"] not in ("approved", "auto")))
        checks.append(_check("cashflow_ready", "现金流全部确认且净额与资金变动相符", flow["complete"],
                             f"待确认 {flow['pending_count']} 笔，金额 {flow['pending_amount']}，" + "、".join(pending[:10])
                             if pending else ("" if flow["balanced"] else "现金流净额与资金变动不符")))
        checks.extend(self._transfer_checks(cursor, month))
        checks.extend(self._grouped_checks(cursor, month))
        # 财务第④期：固定资产卡片与总账对账（只提醒）。
        checks.extend(self._asset_close_checks(cursor, month))
        checks.extend(self._payroll_close_checks(cursor, month))
        cursor.execute("SELECT COALESCE(SUM(debit), 0) AS d, COALESCE(SUM(credit), 0) AS c FROM finance_gl_entries"
                       " WHERE is_cancelled=0 AND posting_date <= %s", (end,))
        totals = fetchone(cursor)
        checks.append(_check("trial_balanced", "资产负债表平衡（试算平衡）", Decimal(totals["d"]) == Decimal(totals["c"])))
        # 7. fund account balance equals the declared closing balance of its sources.
        by_account: dict[str, list[dict[str, Any]]] = {}
        for source in sources:
            by_account.setdefault(source["fund_account"], []).append(source)
        mismatched, unverifiable = [], []
        for code, account_sources in by_account.items():
            declared = ZERO
            complete = True
            for source in account_sources:
                cursor.execute("SELECT closing_balance FROM finance_source_batches WHERE source_id=%s AND status='accepted'"
                               " AND period_end=%s AND closing_balance IS NOT NULL", (source["id"], end))
                row = fetchone(cursor)
                if row is None:
                    complete = False
                    break
                declared += Decimal(row["closing_balance"])
            if not complete:
                unverifiable.append(code)
            elif balance(code) != declared:
                mismatched.append(f"{code}（账面 {balance(code):.2f}，来源 {declared:.2f}）")
        if mismatched:
            checks.append(_check("fund_reconciled", "资金科目余额等于连接器声明的期末余额（差异见余额调节表）", False,
                                 "；".join(mismatched), blocking=False))
        if unverifiable:
            checks.append(_check("fund_unverifiable", "部分资金科目无法对账（来源未声明期末余额）", False,
                                 "、".join(unverifiable), blocking=False))
        from shared.finance.business import valid_cost, posted, source_differences
        cursor.execute("SELECT * FROM finance_business_orders WHERE book_id=%s AND dispatch_status IN ('pending','confirmed') AND open_date BETWEEN %s AND %s", (self.book_id,start,end))
        waiting = []
        orders=fetchall(cursor)
        changes=source_differences(cursor,[r["id"] for r in orders],lock=True)
        for row in orders:
            if row["dispatch_status"] != "confirmed":
                waiting.append(row["own_no"]+"待核对发货")
            if row["id"] in changes:
                waiting.append(row["own_no"]+"原始单据有变更")
            done = posted(cursor,row["id"])
            for kind,label in (("revenue","收入"),("cost","成本")):
                if row[kind] is None or (kind=="cost" and not valid_cost(cursor,row)):
                    waiting.append(row["own_no"]+label+"未确认")
                elif row[kind] and kind not in done:
                    waiting.append(row["own_no"]+label+"未入账")
            if row["issue"] or row["source_alert"]:
                waiting.append(row["own_no"]+(row["source_alert"] or row["issue"]))
        cursor.execute("SELECT COUNT(*) n FROM finance_cash_registrations r WHERE posting_date BETWEEN %s AND %s"
                       " AND NOT EXISTS (SELECT 1 FROM finance_voucher_sources s WHERE s.kind='cash' AND s.source_id=r.id AND s.active=1)", (start,end))
        cash=fetchone(cursor)["n"]
        if cash:
            waiting.append(f"出纳未处理 {cash} 笔")
        cursor.execute("SELECT COUNT(*) n FROM finance_order_adjustments a WHERE a.superseded=0 "
                       "AND a.posting_date<=%s AND NOT EXISTS (SELECT 1 FROM finance_voucher_sources s "
                       "WHERE s.book_id=a.book_id AND s.kind=CAST(CONCAT(a.kind,'_delta') AS BINARY) AND s.active_id=a.id)", (end,))
        deltas = fetchone(cursor)["n"]
        if deltas:
            waiting.append(f"收入或成本差额未入账 {deltas} 笔")
        from shared.finance.imports import pending_platform
        from shared.finance.driver_finance import DRIVER_KINDS, driver_sources, unresolved_income
        unresolved=unresolved_income(cursor,month)
        if unresolved:
            waiting.append(f"派件实结异常待核 {unresolved} 票")
        for kind, label in DRIVER_KINDS.items():
            pending = driver_sources(cursor, kind, month=month, assigned_only=True)
            if pending:
                waiting.append(f"{label}待入账 {len(pending)} 笔")
        unsettled = pending_platform(cursor,self.book_id,month=month)
        if unsettled:
            waiting.append(f"平台应付未结算 {len(unsettled)} 笔")
        checks.append(_check("waybills_confirmed","本账套业务已确认并入账",not waiting,"、".join(waiting[:30])))
        show_pending=self.principal is not None and self.principal.is_super_admin
        if self.principal and not show_pending:
            cursor.execute("SELECT can_assign FROM finance_book_members WHERE book_id=%s AND user_id=%s",
                           (self.book_id,self.principal.actor_id))
            show_pending=bool((fetchone(cursor) or {}).get("can_assign"))
        if show_pending:
            cursor.execute("SELECT COUNT(*) n FROM finance_business_orders WHERE book_id IS NULL AND open_date BETWEEN %s AND %s",(start,end))
            count=fetchone(cursor)["n"]
            if count:
                checks.append(_check("unassigned_orders","未分配开单",False,f"未分配 {count} 票，请核对归属",blocking=False))
        # 9. no open anomaly.
        cursor.execute("SELECT COUNT(*) AS n FROM finance_anomalies WHERE status='open' AND (period_month IS NULL OR period_month <= %s)", (month,))
        anomalies = int(fetchone(cursor)["n"])
        checks.append(_check("no_open_items", "没有未处理的流水异常", anomalies == 0, f"异常 {anomalies}" if anomalies else ""))
        return checks

    def _snapshot_rows(self, cursor: Any, month: str, *, dimensions=False, legacy=False) -> list[dict[str, Any]]:
        start, end = month_bounds(month)
        cursor.execute(
            totals_sql(dimensions=dimensions, legacy=legacy), (start, start, start, end),
        )
        rows = []
        for row in fetchall(cursor):
            opening, debit, credit = Decimal(row["opening"]), Decimal(row["period_debit"]), Decimal(row["period_credit"])
            labels = {key:row[key] for key in ("site_code","business_line","project_id","party_id")} if dimensions else {}
            rows.append({**labels, "account_code": row["account_code"], "opening_net": opening, "period_debit": debit,
                         "period_credit": credit, "closing_net": opening + debit - credit})
        return rows

    @staticmethod
    def _digest(value: Any) -> str:
        return hashlib.sha256(json_text(value).encode("utf-8")).hexdigest()

    @staticmethod
    def _stored_dimensions(cursor, close_id):
        cursor.execute(
            "SELECT account_code,site_code,business_line,project_id,party_id,opening_net,period_debit,period_credit,closing_net"
            " FROM finance_dimension_snapshots WHERE close_id=%s ORDER BY row_no",
            (close_id,),
        )
        return fetchall(cursor)

    def _save_dimensions(self, cursor, month, close_id, totals):
        rows = self._snapshot_rows(cursor, month, dimensions=True)
        amounts = ("opening_net", "period_debit", "period_credit", "closing_net")
        keys = ("account_code", "site_code", "business_line", "project_id", "party_id", *amounts)
        if rows:
            cursor.executemany(
                "INSERT INTO finance_dimension_snapshots(close_id,row_no,account_code,site_code,business_line,project_id,"
                "party_id,opening_net,period_debit,period_credit,closing_net) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(close_id, i, *(r[k] for k in keys)) for i, r in enumerate(rows)],
            )
        stored = self._stored_dimensions(cursor, close_id)
        grouped = {}
        for row in stored:
            group = grouped.setdefault(row["account_code"], dict.fromkeys(amounts, ZERO))
            for key in amounts:
                group[key] += row[key]
        if stored != rows or grouped != {r["account_code"]: {k: r[k] for k in amounts} for r in totals}:
            raise FinanceError("DIMENSION_SNAPSHOT_MISMATCH", "辅助余额快照与科目余额不一致。")
        cursor.execute(
            "UPDATE finance_period_closes SET report_version=7,dimension_hash=%s WHERE id=%s",
            (self._digest(stored), close_id),
        )

    def period_status(self, month: Any) -> dict[str, Any]:
        month = parse_month(month)

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT status, version FROM finance_periods WHERE period_month=%s", (month,))
            period = fetchone(cursor) or {"status": "open", "version": 1}
            cursor.execute("SELECT * FROM finance_period_closes WHERE period_month=%s ORDER BY version DESC", (month,))
            closes = []
            for row in fetchall(cursor):
                closes.append({"id": int(row["id"]), "version": int(row["version"]), "status": row["status"],
                               "net_profit": f"{Decimal(row['net_profit']):.4f}", "closing_voucher_id": row["closing_voucher_id"],
                               "year_end_voucher_id": row["year_end_voucher_id"], "closed_by": row["closed_by"],
                               "closed_at": row["closed_at"].isoformat(sep=" ", timespec="seconds"),
                               "reopened_by": row["reopened_by"], "reopen_reason": row["reopen_reason"],
                               "report_version": row["report_version"], "dimension_hash": row["dimension_hash"],
                               "trial_balance_sha256": row["trial_balance_sha256"]})
            snapshot_matches = None
            if period["status"] == "closed" and closes:
                cursor.execute("SELECT account_code, opening_net, period_debit, period_credit, closing_net FROM finance_account_balances"
                               " WHERE close_id=%s ORDER BY account_code", (closes[0]["id"],))
                stored = [{**r, **{k: Decimal(r[k]) for k in ("opening_net", "period_debit", "period_credit", "closing_net")}}
                          for r in fetchall(cursor)]
                latest = closes[0]
                snapshot_matches = stored == self._snapshot_rows(cursor, month, legacy=not latest["report_version"])
                if latest["report_version"]:
                    dimensions = self._stored_dimensions(cursor, latest["id"])
                    snapshot_matches = (snapshot_matches and self._digest(dimensions) == latest["dimension_hash"]
                                        and dimensions == self._snapshot_rows(cursor, month, dimensions=True))
            checks = self._period_checks(cursor, month) if period["status"] != "closed" else []
            return {"month": month, "status": period["status"], "version": int(period["version"]), "checks": checks,
                    "groups": _groups(checks),
                    "can_close": period["status"] != "closed" and all(c["ok"] for c in checks if c["blocking"]),
                    "closes": closes, "snapshot_matches": snapshot_matches}

        return self._read(work)

    def close_period(self, month: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        month = parse_month(month)
        if payload and set(payload) - {"note"}:
            raise FinanceValidationError("封账请求包含不支持的字段。")
        canonical = parse_request_id(request_id)
        start, end = month_bounds(month)

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            cursor.execute("INSERT IGNORE INTO finance_periods (period_month) VALUES (%s)", (month,))
            cursor.execute("SELECT status, version FROM finance_periods WHERE period_month=%s FOR UPDATE", (month,))
            period = fetchone(cursor)
            if period["status"] != "open":
                raise FinanceError("PERIOD_ALREADY_CLOSED", f"{month} 已封账。")
            checks = self._period_checks(cursor, month)
            failed = [c for c in checks if c["blocking"] and not c["ok"]]
            if failed:
                raise FinanceError("PERIOD_CHECKS_FAILED", "封账前检查未通过：" + "；".join(c["label"] for c in failed) + "。",
                                   details={"checks": checks}, http_status=422)
            pl_report = self._profit_loss_in(cursor, month)
            profit = Decimal(pl_report["net_profit"])
            # 财务第②期（2026-12-05 用户定）：封账不再生成结转凭证，结转凭证在“期末结转”页由人生成；
            # 这里只记下本月结转损益、年末结转的最后一张凭证供查看。
            cursor.execute(
                "SELECT t.kind, MAX(v.id) AS voucher_id FROM finance_vouchers v JOIN finance_transfer_templates t"
                " ON v.ref_id=CONCAT(t.id, ':', %s) WHERE v.ref_type='transfer_template' AND v.status='submitted'"
                " AND t.kind IN ('profit_loss', 'year_end') GROUP BY t.kind", (month,))
            latest = {row["kind"]: row["voucher_id"] for row in fetchall(cursor)}
            closing_voucher_id, year_end_voucher_id = latest.get("profit_loss"), latest.get("year_end")
            snapshot = self._snapshot_rows(cursor, month)
            if sum((r["closing_net"] for r in snapshot), ZERO) != 0:
                raise FinanceError("SNAPSHOT_MISMATCH", "余额快照借贷不平，封账已撤销。", http_status=500)
            tb_hash = self._digest([{k: (format(v, "f") if isinstance(v, Decimal) else v) for k, v in r.items()} for r in snapshot])
            pl_hash = self._digest(pl_report)
            cursor.execute(
                "INSERT INTO finance_period_closes (period_month, version, status, closing_voucher_id, year_end_voucher_id, checks_json,"
                " trial_balance_sha256, profit_loss_sha256, net_profit, closed_by) VALUES (%s, %s, 'closed', %s, %s, %s, %s, %s, %s, %s)",
                (month, int(period["version"]), closing_voucher_id, year_end_voucher_id, json_text(checks), tb_hash, pl_hash, profit,
                 actor.label),
            )
            close_id = int(cursor.lastrowid)
            self._save_dimensions(cursor, month, close_id, snapshot)
            cursor.executemany(
                "INSERT INTO finance_account_balances (close_id, account_code, opening_net, period_debit, period_credit, closing_net)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                [(close_id, r["account_code"], r["opening_net"], r["period_debit"], r["period_credit"], r["closing_net"]) for r in snapshot],
            )
            cursor.execute("SELECT COUNT(*) AS n, COALESCE(SUM(closing_net), 0) AS total, COALESCE(SUM(period_debit), 0) AS d"
                           " FROM finance_account_balances WHERE close_id=%s", (close_id,))
            readback = fetchone(cursor)
            if (int(readback["n"]) != len(snapshot) or Decimal(readback["total"]) != 0
                    or Decimal(readback["d"]) != sum((r["period_debit"] for r in snapshot), ZERO)):
                raise FinanceError("SNAPSHOT_MISMATCH", "余额快照回读不一致，封账已撤销。", http_status=500)
            cursor.execute("UPDATE finance_periods SET status='closed', updated_by=%s WHERE period_month=%s", (actor.label, month))
            return {"id": close_id, "month": month, "version": int(period["version"]), "status": "closed",
                    "closing_voucher_id": closing_voucher_id, "year_end_voucher_id": year_end_voucher_id,
                    "net_profit": f"{profit:.4f}", "trial_balance_sha256": tb_hash}

        return self._write(request_id=canonical, action="period.close", target_type="period", target_id=month,
                           payload=payload or {}, actor=actor, work=work)

    def reopen_period(self, month: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        month = parse_month(month)
        reason = optional_text((payload or {}).get("reason"), "反结账原因", 255)
        if not reason:
            raise FinanceValidationError("请填写反结账原因。", code="REOPEN_REASON_REQUIRED")

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT status, version FROM finance_periods WHERE period_month=%s FOR UPDATE", (month,))
            period = fetchone(cursor)
            if period is None or period["status"] != "closed":
                raise FinanceError("PERIOD_NOT_CLOSED", f"{month} 未封账。")
            cursor.execute("SELECT period_month FROM finance_periods WHERE status='closed' AND period_month > %s LIMIT 1", (month,))
            if cursor.fetchone():
                raise FinanceError("PERIOD_REOPEN_ORDER", "请先反结账更晚的月份。")
            cursor.execute("SELECT * FROM finance_period_closes WHERE period_month=%s AND status='closed' ORDER BY version DESC LIMIT 1 FOR UPDATE",
                           (month,))
            close = fetchone(cursor)
            cursor.execute("UPDATE finance_periods SET status='open', version=version+1, updated_by=%s WHERE period_month=%s",
                           (actor.label, month))
            # 第②期前封账自动生成的结转凭证（ref_type='period_close'）照旧冲销；
            # 之后的结转凭证由人生成，反结账不动它们（要重转就删掉后重新生成，或只转差额）。
            for voucher_id in (close or {}).get("year_end_voucher_id"), (close or {}).get("closing_voucher_id"):
                if voucher_id and self._voucher_row(cursor, int(voucher_id))["ref_type"] == "period_close":
                    self._cancel_in_tx(cursor, int(voucher_id), f"反结账 {month}：{reason}", actor)
            if close:
                cursor.execute("UPDATE finance_period_closes SET status='reopened', reopened_by=%s, reopened_at=CURRENT_TIMESTAMP(6),"
                               " reopen_reason=%s WHERE id=%s", (actor.label, reason, close["id"]))
            return {"month": month, "status": "open", "version": int(period["version"]) + 1}

        return self._write(request_id=request_id, action="period.reopen", target_type="period", target_id=month,
                           payload={"reason": reason}, actor=actor, work=work)
