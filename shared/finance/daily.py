"""Daily diagnostic readout. No journal, reconciliation or closing writes."""

import datetime as dt
import json
from decimal import Decimal
from zoneinfo import ZoneInfo

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import parse_date, optional_text
from shared.finance.cash.cod import cod_report

ZONE = ZoneInfo("Asia/Shanghai")


def decode(val):
    return json.loads(val) if isinstance(val, str) else val


def _day(value):
    day = parse_date(value, "业务日期")
    if day > dt.datetime.now(ZONE).date():
        raise FinanceValidationError("不能核对未来日期。")
    return day


def _fund_facts(c, accounts, day):
    """Read cash balances and statement coverage in the current book transaction."""
    cash, statements = [], []
    for fund in accounts:
        if fund["daily_scope"] != "business":
            continue
        if fund["kind"] == "cash":
            cash.append(fund["account_code"])
        elif fund["kind"] != "platform" or fund["platform_account_id"]:
            statements.append(fund["account_code"])

    balances, covered = {}, set()
    for start in range(0, len(cash), 500):
        codes = cash[start : start + 500]
        marks = ",".join(["%s"] * len(codes))
        c.execute(
            "SELECT f.account_code,COALESCE(SUM(g.debit-g.credit),0) AS balance"
            " FROM finance_fund_accounts f LEFT JOIN finance_gl_entries g ON g.account_code=f.account_code"
            " AND g.is_cancelled=0 AND g.posting_date<=%s"
            f" WHERE f.account_code IN ({marks}) GROUP BY f.account_code",
            (day, *codes),
        )
        balances.update((row["account_code"], row["balance"]) for row in fetchall(c))

    for start in range(0, len(statements), 500):
        codes = statements[start : start + 500]
        marks = ",".join(["%s"] * len(codes))
        c.execute(
            "SELECT DISTINCT s.fund_account FROM finance_source_lines l JOIN finance_sources s ON s.id=l.source_id"
            f" WHERE l.is_active=1 AND l.business_date=%s AND s.fund_account IN ({marks})",
            (day, *codes),
        )
        covered.update(row["fund_account"] for row in fetchall(c))
        missing = [code for code in codes if code not in covered]
        if missing:
            marks = ",".join(["%s"] * len(missing))
            c.execute(
                "SELECT s.fund_account,b.declares_json FROM finance_source_batches b"
                " JOIN finance_sources s ON s.id=b.source_id"
                f" WHERE s.fund_account IN ({marks}) AND b.status='accepted' AND b.period_start<=%s AND b.period_end>=%s",
                (*missing, day, day),
            )
            for row in fetchall(c):
                code = row["fund_account"]
                if code not in covered and decode(row["declares_json"]).get("complete_period"):
                    covered.add(code)
    return balances, covered


def _imports(c, day):
    # A batch covers its whole declared period. Use the opening balance for the
    # first active line only. A missing intermediate balance breaks the chain.
    c.execute(
        """WITH batches AS (
            SELECT b.id,b.status,b.row_count,b.inflow,b.outflow,b.opening_balance,b.closing_balance,
                   b.checks_json,b.evidence_kind,s.display_name
            FROM finance_source_batches b JOIN finance_sources s ON s.id=b.source_id
            JOIN finance_fund_accounts f ON f.account_code=s.fund_account AND f.is_enabled=1 AND f.daily_scope='business'
            WHERE b.status<>'superseded' AND b.period_start<=%s AND b.period_end>=%s
        ), ordered_lines AS (
            SELECT l.batch_id,l.amount,l.balance_after,
                   CASE WHEN ROW_NUMBER() OVER batch_order=1 THEN b.opening_balance
                        ELSE LAG(l.balance_after) OVER batch_order END AS prior_balance
            FROM batches b JOIN finance_source_lines l ON l.batch_id=b.id AND l.is_active=1
            WINDOW batch_order AS (PARTITION BY l.batch_id ORDER BY l.business_date,l.id)
        ), totals AS (
            SELECT batch_id,COUNT(*) AS n,SUM(amount) AS net,
                   MAX(prior_balance IS NOT NULL AND balance_after IS NOT NULL) AS compared,
                   MAX(prior_balance+amount<>balance_after) AS mismatch
            FROM ordered_lines GROUP BY batch_id
        )
        SELECT b.*,COALESCE(t.n,0) AS n,COALESCE(t.net,0) AS net,t.compared,t.mismatch
        FROM batches b LEFT JOIN totals t ON t.batch_id=b.id ORDER BY b.id""",
        (day, day),
    )
    for b in fetchall(c):
        meta = decode(b["checks_json"])
        ok = b["status"] == "accepted" and b["row_count"] == b["n"] and b["inflow"] - b["outflow"] == b["net"]
        detail = f"批次 {b['id']} · 声明 {b['row_count']} · 入库 {b['n']}"
        if b["evidence_kind"] == "import":
            if isinstance(meta, dict) and "valid" in meta:
                ok = ok and meta["valid"] == b["n"] + meta["duplicates"] and not meta["rejected"]
                detail += f" · 有效 {meta['valid']} · 重复 {meta['duplicates']} · 拒绝 {meta['rejected']}"
            else:
                detail += " · 历史批次无重复行统计"
        if b["opening_balance"] is not None and b["closing_balance"] is not None:
            ok = ok and b["opening_balance"] + b["net"] == b["closing_balance"]
        checked = b["compared"]
        ok = ok and not b["mismatch"]
        yield (
            "导入 · " + b["display_name"],
            ("存在差异" if not ok else "正常" if checked else "无法核实"),
            detail + (" · 余额链" if checked else " · 缺少连续余额"),
        )


class DailyMixin:
    def _checks_on(self, c, day):
        month = day.strftime("%Y-%m")
        items = []

        def add(label, state, detail):
            items.append(dict(label=label, state=state, detail=detail))

        def check(label, n, summary):
            add(label, "存在差异" if n else "正常", summary)

        c.execute(
            "SELECT COALESCE(SUM(debit-credit),0) AS delta FROM finance_gl_entries WHERE is_cancelled=0 AND posting_date<=%s",
            (day,),
        )
        delta = fetchone(c)["delta"]
        check("总账平衡", delta, f"借贷差额 {delta}")
        diff = self._party_diffs(c, day)
        check("往来核对", len(diff), f"{len(diff)} 项差异")
        for item in diff:
            add(
                "往来 · " + item["account_code"],
                "存在差异",
                f"单位编号 {item['party_id']} · 总账 {item['gl']} · 子账 {item['items']}",
            )
        accounts = self._fund_rows(c, enabled_only=True)
        balances, covered = _fund_facts(c, accounts, day)
        for account in accounts:
            code = account["account_code"]
            if account["daily_scope"] == "excluded":
                continue
            name = "资金 · " + account["display_name"] + " · " + (account["daily_owner"] or "未指定负责人")
            if account["daily_scope"] != "business":
                add(name, "未配置", "请确认是否为经营专户，个人或混用账户请排除。")
                continue
            if account["kind"] == "cash":
                add(name, "待盘点", f"账面 {balances[code]} · 未提供实盘数")
                continue
            if account["kind"] == "platform" and not account["platform_account_id"]:
                add(name, "未配置", "未绑定经营平台账户")
                continue
            if code not in covered:
                add(name, "尚未导入", "没有当日流水或完整期间声明")
                continue
            view = self._reconciliation_on(c, code, day)
            if view["bank_balance"] is None:
                add(name, "无法核实", "未提供期初或来源余额")
                continue
            delta = Decimal(view["adjusted_book"]) - Decimal(view["adjusted_bank"])
            outstanding = sum(
                len(view[k]["rows"])
                for k in ("bank_in_book_not", "bank_out_book_not", "book_in_bank_not", "book_out_bank_not")
            )
            check(
                name,
                delta or outstanding,
                f"账面 {view['book_balance']} · 来源 {view['bank_balance']} · 未达 {outstanding} 笔 · 调节后差额 {delta}",
            )
        for label, state, detail in _imports(c, day):
            add(label, state, detail)
        queue = [
            x
            for x in self._waybill_queue(c, month)["rows"]
            if x["open_date"] <= str(day) and x["status"] in ("pending", "changed", "cancelled_posted")
        ]
        check("开单确认", len(queue), f"本月至今待处理 {len(queue)} 笔")
        cod = [x for x in cod_report(c, day) if x["status"] != "已结清"]
        check("代收货款", len(cod), f"未结清或待核实 {len(cod)} 笔")
        flow = self._flow_report(c, month, through=day)
        check(
            "现金流量",
            not flow["complete"],
            f"本月至今待确认 {flow['pending_count']} 笔 · 金额 {flow['pending_amount']}",
        )
        c.execute(
            "SELECT COUNT(*) AS n FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
            " JOIN finance_vouchers v ON v.id=g.voucher_id WHERE g.is_cancelled=0 AND g.posting_date=%s AND v.voucher_type NOT IN ('opening','closing')"
            " AND COALESCE(g.waybill_no,'')='' AND a.account_type IN ('income','cost')",
            (day,),
        )
        n = fetchone(c)["n"]
        check("单票毛利", n, f"当天未归集 {n} 笔")
        return items

    def daily_history(self, date):
        day = _day(date)

        def work(c):
            c.execute("SELECT daily_notify,start_month FROM finance_settings WHERE id=1")
            settings = fetchone(c)
            c.execute("SELECT * FROM finance_daily_checks WHERE business_day=%s ORDER BY id DESC LIMIT 50", (day,))
            runs = [
                dict(
                    id=x["id"],
                    created=str(x["created_at"])[:19],
                    actor=x["actor"],
                    delivery=x["delivery"],
                    items=decode(x["result_json"]),
                )
                for x in fetchall(c)
            ]
            c.execute(
                "SELECT n.check_id,n.body,n.actor FROM finance_daily_notes n JOIN finance_daily_checks d ON d.id=n.check_id WHERE d.business_day=%s ORDER BY n.id DESC",
                (day,),
            )
            return dict(
                day=str(day),
                notify=bool(settings["daily_notify"]),
                start_month=settings["start_month"],
                runs=runs,
                notes=fetchall(c),
            )

        return self._read(work)

    def _save_daily(self, c, day, actor, scheduled):
        c.execute("SELECT start_month,daily_notify FROM finance_settings WHERE id=1 FOR UPDATE")
        settings = fetchone(c)
        if not settings["start_month"] or str(day)[:7] < settings["start_month"]:
            if scheduled:
                return None
            raise FinanceValidationError("请选择总账启用后的日期。")
        if scheduled:
            c.execute("SELECT id FROM finance_daily_checks WHERE scheduled_day=%s", (day,))
            if fetchone(c):
                return None
        try:
            items = self._checks_on(c, day)
        except FinanceError as e:
            items = [dict(label="查询", state="查询失败", detail=e.code)]
        issues = [x for x in items if x["state"] != "正常"]
        digest = self._digest(issues)
        c.execute(
            "SELECT issue_hash FROM finance_daily_checks WHERE delivery='sent' OR issue_hash=%s ORDER BY id DESC LIMIT 1",
            (self._digest([]),),
        )
        previous = fetchone(c)
        send = bool(
            settings["daily_notify"] and issues and scheduled and (not previous or previous["issue_hash"] != digest)
        )
        c.execute(
            "INSERT INTO finance_daily_checks(business_day,scheduled_day,result_json,issue_hash,actor,delivery) VALUES(%s,%s,%s,%s,%s,%s)",
            (day, day if scheduled else None, json_text(items), digest, actor, "queued" if send else "none"),
        )
        return dict(id=c.lastrowid, day=str(day), issues=len(issues), send=send)

    def change_daily(self, payload, *, actor, request_id):
        if not isinstance(payload, dict):
            raise FinanceValidationError("对账操作无效。")
        day = _day(payload.get("date"))

        def work(c):
            if set(payload) == {"date", "notify"}:
                if not actor.is_super_admin or type(payload["notify"]) is not bool:
                    raise FinanceError("SUPER_ADMIN_REQUIRED", "仅超级管理员能设置告警。", http_status=403)
                c.execute("UPDATE finance_settings SET daily_notify=%s WHERE id=1", (payload["notify"],))
                return {"notify": payload["notify"]}
            if set(payload) == {"date", "id", "note"}:
                note = optional_text(payload["note"], "处理意见", 500)
                if not note:
                    raise FinanceValidationError("请填写处理意见。")
                c.execute("SELECT id FROM finance_daily_checks WHERE id=%s AND business_day=%s", (payload["id"], day))
                if not fetchone(c):
                    raise FinanceValidationError("请选择当天的核查记录。")
                c.execute(
                    "INSERT INTO finance_daily_notes(check_id,body,actor) VALUES(%s,%s,%s)",
                    (payload["id"], note, actor.label),
                )
                return {"id": c.lastrowid}
            if set(payload) != {"date"}:
                raise FinanceValidationError("对账字段无效。")
            return self._save_daily(c, day, actor.label, False)

        return self._write(
            request_id=request_id,
            action="daily.check",
            target_type="day",
            target_id=str(day),
            actor=actor,
            payload=payload,
            work=work,
        )

    def run_daily(self, now, notify):
        now = now.astimezone(ZONE)
        day = now.date() - dt.timedelta(days=1 if now.hour >= 9 else 2)
        with self._transaction(write=True) as c:
            result = self._save_daily(c, day, "每日自动核对", True)
        if result and result["send"]:
            sent = False
            try:
                sent = notify(
                    {
                        "anomaly_type": "DAILY_CHECK",
                        "title": "财务对账异常",
                        "details": f"{day} · {result['issues']} 项异常或待核实",
                        "admin_url": f"/modules/finance/funds?book_id={self.book_id}#daily",
                    }
                )
            finally:
                with self._transaction(write=True) as c:
                    c.execute(
                        "UPDATE finance_daily_checks SET delivery=%s WHERE id=%s",
                        ("sent" if sent else "failed", result["id"]),
                    )
        return result
