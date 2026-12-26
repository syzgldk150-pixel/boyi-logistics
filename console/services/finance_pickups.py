"""接货等发货费用。复用财务账套与会计角色检查。"""

from decimal import Decimal
from urllib.parse import quote

from console.services.finance_workbench import scoped
from shared.finance.xlsx import write_xlsx

_BASE = "/finance/driver-pickups"
_READ = {_BASE, _BASE + "/orders", _BASE + "/export"}
_WRITE = {_BASE + "/" + name for name in ("create", "confirm", "void", "allocate", "settle", "pay")}
_STATUS = {"draft": "草稿", "confirmed": "待结算", "settled": "待付款", "paid": "已付款", "void": "已作废"}


def pickup_export(rows):
    data = [
        [
            "费用单号",
            "司机",
            "业务日",
            "趟次或业务编号",
            "费用名称",
            "协商金额",
            "状态",
            "结算单号",
            "结算日期",
            "付款日",
            "资金科目",
            "付款流水号",
            "附件引用",
            "分摊日",
            "自有单号",
            "分摊金额",
            "备注",
        ]
    ]
    for row in rows:
        for i, line in enumerate(row["allocations"] or [{}]):
            data.append(
                [
                    row["id"],
                    row["driver_name"],
                    row["business_date"],
                    row["reference"],
                    row["fee_name"],
                    Decimal(row["amount"]) if not i else None,
                    _STATUS[row["status"]],
                    row["settlement_id"],
                    row["settlement_date"],
                    row["payment_date"],
                    row["account_code"],
                    row["payment_reference"],
                    row["attachment"],
                    (row["allocated_at"] or "")[:10] or None,
                    line.get("own_no"),
                    Decimal(line["allocated_amount"]) if line else None,
                    row["note"],
                ]
            )
    return write_xlsx("接货及其他发货费用", data)


def matches(path, *, write):
    return path in (_WRITE if write else _READ)


def dispatch_pickups(app, handler, path, query, *, write):
    if not matches(path, write=write):
        return False
    ledger = scoped(app, handler)
    if write:
        parsed = app._finance_write_body(handler)
        if parsed:
            body, actor, request = parsed
            app._finance_run(
                handler, lambda: ledger.change_pickup(path.rsplit("/", 1)[1], body, actor=actor, request_id=request)
            )
        return True
    if path == _BASE + "/orders":
        app._finance_run(handler, lambda: ledger.pickup_orders(app._finance_query(query, "number")))
        return True
    month = app._finance_query(query, "month")
    if path == _BASE + "/export":
        rows = ledger.driver_pickups(month)["rows"]
        app._send_bytes(
            handler,
            200,
            pickup_export(rows),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            cache_control="no-store",
            extra_headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(month + "-发货费用.xlsx")},
        )
    else:
        app._finance_run(handler, lambda: ledger.driver_pickups(month))
    return True
