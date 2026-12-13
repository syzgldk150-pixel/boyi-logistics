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


def _imports(c, day):
    c.execute(
        "SELECT b.id,b.status,b.row_count,b.inflow,b.outflow,b.opening_balance,b.closing_balance,b.checks_json,b.evidence_kind,s.display_name"
        " FROM finance_source_batches b JOIN finance_sources s ON s.id=b.source_id"
        " JOIN finance_fund_accounts f ON f.account_code=s.fund_account AND f.is_enabled=1 AND f.daily_scope='business'"
        " WHERE b.status<>'superseded'  AND b.period_start<=%s AND b.period_end>=%s ORDER BY b.id",
        (day, day),
    )
    for b in fetchall(c):
        meta = decode(b["checks_json"])
        c.execute(
            "SELECT COUNT(*) AS n,COALESCE(SUM(amount),0) AS net FROM finance_source_lines WHERE batch_id=%s AND is_active=1",
            (b["id"],),
        )
        totals = fetchone(c)
        ok = b["status"] == "accepted" and b["row_count"] == totals["n"] and b["inflow"] - b["outflow"] == totals["net"]
        detail = f"批次 {b['id']} · 声明 {b['row_count']} · 入库 {totals['n']}"
        if b["evidence_kind"] == "import":
            if isinstance(meta, dict) and "valid" in meta:
                ok = ok and meta["valid"] == totals["n"] + meta["duplicates"] and not meta["rejected"]
                detail += f" · 有效 {meta['valid']} · 重复 {meta['duplicates']} · 拒绝 {meta['rejected']}"
            else:
                detail += " · 历史批次无重复行统计"
        if b["opening_balance"] is not None and b["closing_balance"] is not None:
            ok = ok and b["opening_balance"] + totals["net"] == b["closing_balance"]
        c.execute(
            "SELECT amount,balance_after FROM finance_source_lines WHERE batch_id=%s AND is_active=1 ORDER BY business_date,id",
            (b["id"],),
        )
        prev = b["opening_balance"]
        checked = False
        for row in fetchall(c):
            if prev is not None and row["balance_after"] is not None:
                checked = True
                ok = ok and prev + row["amount"] == row["balance_after"]
            prev = row["balance_after"]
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
        for account in self._fund_rows(c, enabled_only=True):
            code = account["account_code"]
            if account["daily_scope"] == "excluded":
                continue
            name = "资金 · " + account["display_name"] + " · " + (account["daily_owner"] or "未指定负责人")
            if account["daily_scope"] != "business":
                add(name, "未配置", "请确认是否为经营专户，个人或混用账户请排除。")
                continue
            if account["kind"] == "cash":
                c.execute(
                    "SELECT COALESCE(SUM(debit-credit),0) AS balance FROM finance_gl_entries"
                    " WHERE account_code=%s AND is_cancelled=0 AND posting_date<=%s",
                    (code, day),
                )
                add(name, "待盘点", f"账面 {fetchone(c)['balance']} · 未提供实盘数")
                continue
            if account["kind"] == "platform" and not account["platform_account_id"]:
                add(name, "未配置", "未绑定经营平台账户")
                continue
            c.execute(
                "SELECT COUNT(*) AS n FROM finance_source_lines l JOIN finance_sources s ON s.id=l.source_id"
                " WHERE l.is_active=1 AND s.fund_account=%s AND l.business_date=%s",
                (code, day),
            )
            if not fetchone(c)["n"]:
                c.execute(
                    "SELECT declares_json FROM finance_source_batches b JOIN finance_sources s ON s.id=b.source_id"
                    " WHERE s.fund_account=%s AND b.status='accepted' AND b.period_start<=%s AND b.period_end>=%s",
                    (code, day, day),
                )
                if not any(decode(x["declares_json"]).get("complete_period") for x in fetchall(c)):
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
