"""Multi-company finance HTTP operations. Use the existing session / write gates."""

import json
import re
from http import HTTPStatus
from urllib.parse import quote

from console.app_support import current_admin_user
from console.services import finance_scans, finance_yunda_branches
from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from shared.finance.models import parse_month, parse_date
from shared.finance.db import json_text
from shared.finance.driver_finance import DRIVER_KINDS, driver_sources, payment_queue, register_driver_payment
from shared.finance.delivery_income import profit_report
from shared.finance.xlsx import write_xlsx
from shared.identity_routes import console_permission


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

    data = [["开单日期", "自有单号", "开单来源", "渠道", "客户", "下游单号", "收入", "原运输成本", "毛利", "异常", "接货等发货费用", "总成本"]]
    if kind == "fees":
        data = [["渠道", "业务账号", "运单号", "业务日", "流水或趟次", "费用名称", "平台实际金额", "计入成本", "发货分摊金额"]]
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
                        "是" if x["selected_order"] == row["id"] else "否", None,
                    ]
                )
            for fee in row["pickup_allocations"]:
                data.append([
                    "发货", "", row["own_no"], fee["business_date"], fee["reference"],
                    fee["fee_name"], None, "是", amount(fee["amount"]),
                ])
    elif kind == "channels":
        data = [["渠道", "票数", "已确认收入", "原运输成本", "接货等发货费用", "已确认总成本", "完整毛利"]]
        for channel in sorted({r["channel"] for r in rows}):
            group = [r for r in rows if r["channel"] == channel]
            totals = []
            for col in ("revenue", "cost", "pickup_cost", "total_cost", "margin"):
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
                + [row["issue"], amount(row.get("pickup_cost")), amount(row.get("total_cost"))]
            )
    return labels[kind], write_xlsx(labels[kind], data)


GET = {
    *finance_scans.GET,
    *finance_yunda_branches.GET,
    "/finance/business/changes",
    "/finance/statements",
    "/finance/imports/adjustments",
    "/finance/imports/xinxiang",
    "/finance/books",
    "/finance/business/orders",
    "/finance/business/export",
    "/finance/cash-registrations",
    "/finance/imports/history",
    "/finance/imports/delivery",
    "/finance/imports/driver",
    "/finance/driver-payments",
    "/finance/delivery-profit",
    "/finance/imports/platform",
}
POST = {
    *finance_scans.POST,
    *finance_yunda_branches.POST,
    "/finance/business/refresh",
    "/finance/business/pull",
    "/finance/business/acknowledge",
    "/finance/business/dispatch",
    "/finance/business/edit",
    "/finance/business/bind",
    "/finance/business/unbind",
    "/finance/business/exclude",
    "/finance/business/remove",
    "/finance/business/return",
    "/finance/business/accrue",
    "/finance/business/carrier",
    "/finance/statements/preview",
    "/finance/statements/confirm",
    "/finance/statements/payment",
    "/finance/imports/commit-batch",
    "/finance/imports/xinxiang",
    "/finance/imports/xinxiang/excel",
    "/finance/imports/xinxiang/refresh",
    "/finance/imports/results",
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
    "/finance/driver-payments",
    "/finance/imports/preview",
    "/finance/imports/commit",
}


def shipping(app,handler,body,common):
    from shared.finance.business import PLATFORMS, require
    user = getattr(handler,"current_admin_user",None) or current_admin_user() or {}
    perm=console_permission("POST","/waybills/source-refresh")
    if not common["actor"].is_super_admin and (not perm or perm not in (user.get("access_permissions") or ())):
        raise FinanceError("SHIPPING_FORBIDDEN","没有原站寄件查询权限。",http_status=403)
    source = body.get("source")
    require(source in PLATFORMS and set(body) in ({"source"},{"source","account","day"}), "请选择寄件平台、账号和开单日。")
    if "day" in body:
        require(isinstance(body["account"],str) and 0<len(body["account"])<=120,"请选择已授权的业务账号。")
    principal=app._mysql_console_principal(user)
    require(principal,"请使用已登录的后台账号查询。")
    ledger=scoped(app,handler,"orders")
    existing=ledger.check_shipping(body,**common)
    if existing is not None:
        return existing
    try:
        reply=app._agent_request("POST","/internal/v1/mcp/business/finance-shipping-day",
            payload={"params":body,"request_id":common["request_id"],"timeout_sec":90},
            timeout=95, console_principal=principal)
    except Exception:
        raise FinanceError("SHIPPING_OFFLINE","寄件查询超时或不可用，未归集。请核实后续查。") from None
    require(isinstance(reply,dict),"寄件查询响应格式异常，请核实后续查。")
    if reply.get("ok") is not True:
        err=reply.get("error") or {}
        code=err.get("code") if isinstance(err,dict) else ""
        messages={"SHIPPING_LOGIN_REQUIRED":"寄件账号登录已失效，请先到业务账号重新登录。",
                  "SHIPPING_SOURCE_INCOMPLETE":"原站数据不完整或账号范围发生变化，请核实后续查。",
                  "SHIPPING_FORBIDDEN":"没有寄件查询权限。"}
        raise FinanceError("SHIPPING_FAILED",messages.get(code,"寄件查询失败，未导入。请核实账号、权限和原站后续查。"))
    data=reply.get("data")
    require(isinstance(data,dict) and data.get("source")==source,"原平台与本次查询范围不符。")
    if "day" not in body:
        accounts=data.get("accounts")
        require(isinstance(accounts,list) and accounts and all(isinstance(k,str) and k for k in accounts)
                and len(accounts)==len(set(accounts)),"没有可用的寄件账号，请检查账号和同步范围。")
        names=data.get("account_names")
        require(isinstance(names,dict) and names.keys()==set(accounts)
                and all(isinstance(name,str) and name.strip() for name in names.values()),
                "寄件账号备注不完整，请重新读取业务账号。")
        return {"accounts":[{"id": k,"label":names[k]} for k in accounts]}
    return ledger.collect_shipping(body,data,**common)


def matches(path, *, write):
    return path in (POST if write else GET) or (write and bool(re.fullmatch(r"/finance/books/([1-9][0-9]*)/members", path)))


def dispatch(app, handler, path, query, *, write):
    members = re.fullmatch(r"/finance/books/([1-9][0-9]*)/members", path)
    if not matches(path, write=write):
        return False

    if path in finance_yunda_branches.GET | finance_yunda_branches.POST:
        cap = "assign" if write or path.endswith("/progress") else "ledger"
        return finance_yunda_branches.dispatch(app, handler, path, query, scoped(app, handler, cap), write=write)
    if path.startswith("/finance/scans/"):
        return finance_scans.dispatch(app,handler,path,query,scoped(app,handler,"inbox"),write=write)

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
        if path == "/finance/statements":
            return scoped(app,handler,"reference").statements(month)
        if path == "/finance/imports/adjustments":
            return scoped(app,handler).pending_adjustments(month)
        if path == "/finance/imports/xinxiang":
            ledger = scoped(app, handler)
            statement = app._finance_query(query, "id")
            if statement and app._finance_query(query, "status") == "1":
                return ledger.xinxiang_sync_status(statement)
            return ledger.xinxiang_statement(statement) if statement else ledger.xinxiang_list(month)
        if path == "/finance/imports/history":
            return scoped(app, handler).import_history(month)
        if path == "/finance/imports/platform":
            return scoped(app, handler).platform_payments(month)
        if path == "/finance/driver-payments":
            return payment_queue(scoped(app,handler,"assign"),app._finance_query(query,"kind"),app._finance_query(query,"id"))
        if path == "/finance/delivery-profit":
            return profit_report(scoped(app,handler,"assign"),month,app._finance_query(query,"number"),app._finance_query(query,"driver"),app._finance_query(query,"day"))
        if path in ("/finance/imports/delivery","/finance/imports/driver"):
            kind="delivery" if path.endswith("/delivery") else app._finance_query(query,"kind")
            ledger=scoped(app,handler,"ledger" if kind in ("pickup","pickup_cost") else "assign")
            return ledger._read(lambda c:json.loads(json_text(driver_sources(c,kind,month=month))))
        pending = app._finance_query(query, "unassigned") == "1"
        status = app._finance_query(query, "status", "all")
        rows = scoped(app, handler, "assign" if pending else "orders").daily_orders(
            month, unassigned=pending, excluded=status=="excluded")
        day = app._finance_query(query, "day")
        if day and parse_date(day, "开单日").isoformat()[:7] != month:
            raise FinanceValidationError("开单日与所选月份不符。")
        channel = app._finance_query(query, "channel")
        search = app._finance_query(query, "search")
        from shared.finance.business import CHANNELS

        if channel and channel not in CHANNELS:
            raise FinanceValidationError("请选择有效的走货渠道。")
        if status not in ("all", "revenue", "cost", "posted", "issues","pending","confirmed","excluded","monthly","delta"):
            raise FinanceValidationError("请选择有效的开单状态。")
        return [
            r
            for r in rows
            if (not day or r["open_date"] == day)
            and (not channel or r["channel"] == channel)
            and (not search or any(search in (r.get(k) or "") for k in ("own_no","customer","downstream","order_note","carrier","provider_account"))
                 or any(search in (r["raw"].get(k) or "") for k in ("receiver_name","receiver_phone","destination_site"))
                 or any(search in p["number"] for p in r["raw"].get("parcels",[]) if isinstance(p,dict) and isinstance(p.get("number"),str)))
            and (
                status == "all" or status == r.get("dispatch_status")
                or (status=="monthly" and r.get("settlement_type")=="monthly" and not r.get("statement_id"))
                or (status=="delta" and any(not d["voucher_id"] for d in r.get("deltas", [])))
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
    if path == "/finance/imports/xinxiang/excel":
        if app._require_same_origin_write(handler):
            app._finance_run(handler, lambda: app._preview_xinxiang_excel(handler, scoped(app, handler, "assign")))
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
        if path == "/finance/driver-payments":
            return register_driver_payment(scoped(app,handler,"assign"),body,**common)
        if path=="/finance/business/pull":
            return shipping(app,handler,body,common)
        if path=="/finance/statements/preview":
            return scoped(app,handler).preview_statement(body)
        if path=="/finance/statements/confirm":
            return scoped(app,handler).save_statement(body,**common)
        if path=="/finance/statements/payment":
            return scoped(app,handler,"cash").settle_payment(body,**common)
        if path in ("/finance/imports/xinxiang", "/finance/imports/xinxiang/refresh"):
            return app._import_xinxiang(scoped(app, handler, "assign"), body, refresh=path.endswith("/refresh"), **common)
        if path=="/finance/imports/commit-batch":
            return scoped(app,handler).commit_imports(body,**common)
        if path=="/finance/imports/results":
            return scoped(app,handler).import_results(body.get("batch_id"), body.get("digests"))
        if path.startswith("/finance/imports/"):
            ledger = scoped(app, handler, "assign" if body.get("kind") in DRIVER_KINDS.keys()-{"pickup","pickup_cost"} else "ledger")
            return ledger.preview_import(body) if path.endswith("preview") else ledger.commit_import(body, **common)
        action = path.rsplit("/", 1)[1]
        cap = (
            "assign"
            if action in ("assignments", "collect", "charges")
            else ("orders" if action in ("orders","dispatch","edit","bind","remove") else "ledger")
        )
        if action == "orders" and body.get("unassigned"):
            cap = "assign"
        if action=="exclude" and body.get("void_original") is True:
            user=getattr(handler,"current_admin_user",None) or current_admin_user() or {}
            permit=console_permission("POST","/waybills/1/status")
            common["allow_source_void"]=actor.is_super_admin or bool(permit and permit in (user.get("access_permissions") or ()))
        return scoped(app, handler, cap).save_business(action, body, **common)

    app._finance_run(handler, save)
    return True
