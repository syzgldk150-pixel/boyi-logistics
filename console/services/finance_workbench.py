"""Multi-company finance HTTP operations. Use the existing session / write gates."""

import json
import re
from http import HTTPStatus
from urllib.parse import quote

from console.app_support import current_admin_user
from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from shared.finance.models import month_bounds, parse_month, parse_date
from shared.finance.db import fetchall, json_text
from shared.finance.xlsx import write_xlsx


def capability(action):
    if action in ("cash_journal_update", "cash_journal_delete", "cash_category_save", "cash_settings_save"):
        return "ledger"
    if action in ("accounts", "parties", "fund_accounts", "cash_categories", "projects"):
        return "reference"
    if action.startswith(("payroll", "employee", "asset", "department", "social")):
        return "payroll"
    if action.startswith(("cash_", "daily_")) or action == "cod_report":
        return "funds"
    return "ledger"


def actor_for(app, handler):
    user = getattr(handler, "current_admin_user", None) or current_admin_user() or {}
    if user.get("is_legacy_basic_auth") or not user.get("id"):
        raise FinanceError("MYSQL_ADMIN_SESSION_REQUIRED", "请使用后台账号登录。", http_status=403)
    return FinanceActor(
        str(user["id"]),
        str(user.get("display_name") or user.get("username") or ""),
        is_super_admin=app._is_super_admin_user(user),
    )


def scoped(app, handler, cap="ledger"):
    return app._finance_ledger().for_book(
        handler.headers.get("X-Finance-Book") or getattr(handler, "finance_book_id", None), actor_for(app, handler), cap
    )


def report(rows, kind):
    labels = {"daily": "每日总开单表", "fees": "费用明细", "issues": "异常清单", "channels": "按渠道汇总"}
    if kind not in labels:
        raise FinanceValidationError("未知导出类型。")
    from decimal import Decimal

    def amount(value):
        return Decimal(value) if value is not None else None

    data = [["开单日期", "自有单号", "开单来源", "渠道", "客户", "下游单号", "收入", "成本", "毛利", "异常"]]
    if kind == "fees":
        data = [["渠道", "业务账号", "运单号", "扣款日", "流水标识", "费用名称", "实际金额", "计入成本"]]
        for row in rows:
            for x in row["charges"]:
                data.append(
                    [
                        x["provider"],
                        x["account"],
                        x["waybill"],
                        x["business_date"],
                        x["line_key"],
                        x["label"],
                        amount(x["amount"]),
                        "是" if x["selected_order"] == row["id"] else "否",
                    ]
                )
    elif kind == "channels":
        data = [["渠道", "票数", "已确认收入", "已确认成本", "完整毛利"]]
        for channel in sorted({r["channel"] for r in rows}):
            group = [r for r in rows if r["channel"] == channel]
            totals = []
            for col in ("revenue", "cost", "margin"):
                values = [amount(r[col]) for r in group if r[col] is not None]
                totals.append(sum(values) if values and (col != "margin" or len(values) == len(group)) else None)
            data.append([channel, len(group), *totals])
    else:
        for row in rows:
            if kind == "issues" and not row["issue"] and row["margin"] is not None:
                continue
            data.append(
                [row[k] for k in ("open_date", "own_no", "origin", "channel", "customer", "downstream")]
                + [amount(row[k]) for k in ("revenue", "cost", "margin")]
                + [row["issue"]]
            )
    return labels[kind], write_xlsx(labels[kind], data)


GET = {
    "/finance/business/changes",
    "/finance/books",
    "/finance/business/orders",
    "/finance/business/export",
    "/finance/cash-registrations",
    "/finance/imports/history",
    "/finance/imports/delivery",
    "/finance/imports/platform",
}
POST = {
    "/finance/business/refresh",
    "/finance/business/batch",
    "/finance/books",
    "/finance/business/confirm",
    "/finance/business/assignments",
    "/finance/business/orders",
    "/finance/business/charges",
    "/finance/business/link",
    "/finance/business/collect",
    "/finance/business/preview",
    "/finance/cash-registrations",
    "/finance/imports/preview",
    "/finance/imports/commit",
}


def dispatch(app, handler, path, query, *, write):
    members = re.fullmatch(r"/finance/books/([1-9][0-9]*)/members", path)
    if path not in (POST if write else GET) and not (members and write):
        return False

    def read():
        actor = actor_for(app, handler)
        if path == "/finance/books":
            return app._finance_ledger().list_books(actor)
        month = app._finance_query(query, "month")
        if path == "/finance/business/changes":
            return scoped(app, handler).order_changes(app._finance_query(query, "id"))
        if path == "/finance/cash-registrations":
            return scoped(app, handler, "cash").cash_registrations(
                month, date_from=app._finance_query(query, "start"), date_to=app._finance_query(query, "end")
            )
        if path == "/finance/imports/history":
            return scoped(app, handler).import_history(month)
        if path == "/finance/imports/platform":
            return scoped(app, handler).platform_payments(month)
        if path == "/finance/imports/delivery":
            ledger = scoped(app, handler, "assign")

            def settlements(c):
                c.execute(
                    "SELECT id,arrival_to,payable_total,revision FROM finance_delivery_driver_settlements d WHERE status<>'void'"
                    " AND arrival_to BETWEEN %s AND %s AND NOT EXISTS(SELECT 1 FROM finance_voucher_sources s"
                    " WHERE s.kind='delivery' AND s.source_id=d.id AND s.active=1)",
                    month_bounds(parse_month(month)),
                )
                return json.loads(json_text(fetchall(c)))

            return ledger._read(settlements)
        pending = app._finance_query(query, "unassigned") == "1"
        rows = scoped(app, handler, "assign" if pending else "orders").daily_orders(month, unassigned=pending)
        day = app._finance_query(query, "day")
        if day and parse_date(day, "开单日").isoformat()[:7] != month:
            raise FinanceValidationError("开单日与所选月份不符。")
        channel = app._finance_query(query, "channel")
        status = app._finance_query(query, "status", "all")
        search = app._finance_query(query, "search")
        from shared.finance.business import CHANNELS

        if channel and channel not in CHANNELS:
            raise FinanceValidationError("请选择有效的走货渠道。")
        if status not in ("all", "revenue", "cost", "posted", "issues"):
            raise FinanceValidationError("请选择有效的开单状态。")
        return [
            r
            for r in rows
            if (not day or r["open_date"] == day)
            and (not channel or r["channel"] == channel)
            and (not search or any(search in r[k] for k in ("own_no", "customer", "downstream")))
            and (
                status == "all"
                or (status in ("revenue", "cost") and r[status] is None)
                or (status == "posted" and r["posted"])
                or (status == "issues" and (r["issue"] or r["margin"] is None))
            )
        ]

    if not write:
        if path.endswith("/export"):
            name, content = report(read(), app._finance_query(query, "kind", "daily"))
            app._send_bytes(
                handler,
                HTTPStatus.OK,
                content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                cache_control="no-store",
                extra_headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name + ".xlsx")},
            )
        else:
            app._finance_run(handler, read)
        return True
    if path == "/finance/business/preview":
        from console.services.finance_workbook import preview

        if app._require_same_origin_write(handler):
            app._finance_run(handler, lambda: preview(handler, scoped(app, handler, "orders")))
        return True
    parsed = app._finance_write_body(handler)
    if not parsed:
        return True
    body, actor, request = parsed
    common = {"actor": actor, "request_id": request}

    def save():
        if path == "/finance/books" or members:
            if members:
                body.update(action="members", id=int(members[1]))
            return app._finance_ledger().manage_book(body, **common)
        if path == "/finance/cash-registrations":
            return scoped(app, handler, "ledger" if body.get("reason") else "cash").save_registration(body, **common)
        if path.startswith("/finance/imports/"):
            ledger = scoped(app, handler, "assign" if body.get("kind") == "delivery" else "ledger")
            return ledger.preview_import(body) if path.endswith("preview") else ledger.commit_import(body, **common)
        action = path.rsplit("/", 1)[1]
        cap = (
            "assign"
            if action in ("assignments", "collect", "charges")
            else ("orders" if action == "orders" else "ledger")
        )
        if action == "orders" and body.get("unassigned"):
            cap = "assign"
        return scoped(app, handler, cap).save_business(action, body, **common)

    app._finance_run(handler, save)
    return True
