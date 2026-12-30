"""Fixed, read-only report shapes for the internal Yunda branch statement reader."""

import json
import re

from shared.finance.platform_bills import valid_yunda_number
from shared.finance.yunda_source import BATCH, REPORTS, period_dates

FINANCE = "FINANCIAL_SYS"
WALLET = "KY_YFK"
# Menu, tab and application come from the report definition. No client-defined query, host or attachment.
REPORT = {
    "primary_waybill": ("trade_bill_es", "trade_bill_es", WALLET),
    "primary_cash": ("ac_trade_sum_query", "ac_trade_detail_es", WALLET),
    "secondary_cash": ("ac_trade_sum_query", "ac_trade_detail_es", WALLET),
    "secondary_waybill": ("langbenli_mx_all", "liangbenli_mx", FINANCE),
    "secondary_bill": ("rpt_sec_payment", "rpt_sec_payment_mx", FINANCE),
    "customer": ("kfjl_fee_detail", "kfjl_fee_detail", FINANCE),
    "branches": ("account_bal_rebuild", "account_bal_rebuild", FINANCE),
    "dispatch": ("jpjydfyb1", "jjydfyb_002", FINANCE),
    "send": ("jpjydfyb1", "jjydfyb_001", FINANCE),
}
MENU_PARAMS = {"langbenli_mx_all": {"all": 1}, "rpt_sec_payment": {}, "kfjl_fee_detail": {}, "account_bal_rebuild": {}, "jpjydfyb1": {"all": 1}}
CASH = ("trade_time serial_no branch_code branch_name super_branch_code branch_sub_type income expend old_amount "
        "new_amount project_id project_name sub_project_name trade_type account_type_name")
FIELDS = {
    "primary_waybill": ("shipment_id trade_time setlm_date serial_no prpmt_serial_no branch_code branch_name "
                        "project_id project_parent_name project_sub_name setlm_exp trade_amount trade_type_name"),
    "primary_cash": CASH, "secondary_cash": CASH,
    "secondary_waybill": ("shipment_id trade_time buz_date branch_name branch_code branch_code_lb "
                          "project_parent_name project_sub_name fee_belong shou_ru zhi_chu"),
    "secondary_bill": ("shipment_id pay_org_id pay_org_name setlm_date exp_type_name setlm_exp "
                       "setlm_exp_main setlm_exp_diff main_org_name"),
    "customer": ("shipment_id trade_date income_amount expense_amount shoufu_status_name shoufu_amount manual_amount "
                 "fee_parent_name fee_sub_name send_sign_flag_name send_sign_site_name"),
    "branches": "branch_code branch_name super_branch_code super_branch_name branch_status account_status account_type",
    "dispatch": ("shipment_id sign_time sign_date send_parent_site_id sign_site_id sign_site_name sign_parent_site_id dispatch_site_id "
                 "dispatch_site_name dispatch_parent_site_id data_status_name trade_amount_67 trade_amount_87"),
    "send": "shipment_id send_time send_site_id send_parent_site_id data_status_name",
}
REQUIRED = {
    "primary_waybill": "serial_no project_parent_name setlm_exp trade_time",
    "primary_cash": "serial_no project_name income expend old_amount new_amount",
    "secondary_cash": "serial_no project_name income expend old_amount new_amount",
    "secondary_waybill": "shipment_id trade_time branch_name branch_code project_parent_name shou_ru zhi_chu fee_belong",
    "secondary_bill": "shipment_id pay_org_name exp_type_name setlm_date setlm_exp setlm_exp_main",
    "customer": "shipment_id fee_parent_name trade_date expense_amount income_amount shoufu_status_name",
    "branches": "branch_code branch_name branch_status account_status",
    "dispatch": "shipment_id sign_site_id sign_site_name",
    "send": "shipment_id",
}
_REF = re.compile(r"(快运单号|运单编号|运单号|工单号|仲裁单号|运单|单号|货号)\s*[：:=]?\s*([a-zA-Z0-9_-]{5,100})(?![a-zA-Z0-9_-])")


_OWNER = re.compile(r"(?:责任分部|责任网点|考核网点|承担网点)(?:名称)?\s*[：:=]\s*"
                    r"([\u4e00-\u9fffA-Za-z0-9·_-]{2,70}分部)(?:[（(](\d{3,22})[）)])?(?=$|[\s，,。；;])")


def validate(params, scope, dates, paging):
    allowed = {"platform", "account_id", "action", "filters", "start", "end", "page", "page_size", "waybills"}
    filters = params.get("filters")
    if not isinstance(filters, dict) or set(filters) not in ({"report"}, {"report", "window"}) or params.keys() - allowed:
        raise ValueError("invalid report")
    kind = filters["report"]
    if not isinstance(kind, str) or kind not in REPORTS:
        raise ValueError("unknown report")
    start, end = dates(params)
    page, size = paging(params)
    if (start, end) != period_dates(start[:7]) or size != 200:
        raise ValueError("invalid month or page")
    window = filters.get("window")
    if "window" in filters:
        from datetime import datetime
        if (kind != "secondary_waybill" or not isinstance(window, list) or len(window) != 2
                or not all(isinstance(t, str) and len(t) == 19 for t in window)
                or not start + " 00:00:00" <= window[0] <= window[1] <= end + " 23:59:59"):
            raise ValueError("invalid time slice")
        for t in window:
            datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
    numbers = params.get("waybills", [])
    if ("waybills" in params and (kind not in {"dispatch", "send", "secondary_bill"}
            or not isinstance(numbers, list) or not 1 <= len(numbers) <= BATCH
            or not all(valid_yunda_number(x) for x in numbers) or len(numbers) != len(set(numbers)))):
        raise ValueError("invalid waybills")
    return dict(scope, report=kind, start=start, end=end, page=page, page_size=size, waybills=numbers, window=window)


def _filters(kind, query):
    start, end = query["start"] + " 00:00:00", query["end"] + " 23:59:59"
    numbers = "\n".join(query["waybills"])
    if kind == "primary_waybill":
        return dict(queryType="2", timeType="1", start_time=start, endTime=end, wayBill="", all=1,
                    project_id="", project_er="", tradeType=" ", data_source=" ", super_branch="", branch="",
                    remark_info="", projectIdText="", projectErText="")
    if kind in ("primary_cash", "secondary_cash"):
        return dict(initSearch=1, start_time=start, end_time=end, tradeType="", project_id="", project_er="",
                    sub_data_display="21" if kind == "secondary_cash" else "")
    if kind == "secondary_waybill":
        start, end = query.get("window") or (start, end)
        return dict(start_time=start, end_time=end, all=1, branch_code_lb="21", shipment_ids="")
    if kind == "secondary_bill":
        return dict(date_type="" if numbers else "0", start_enter_time="" if numbers else start,
                    end_enter_time="" if numbers else end, way_bill=numbers, bill_type="")
    if kind == "customer":
        return dict(start_date=query["start"], end_date=query["end"], shipment_id="", shoufu_status="")
    if kind == "branches":
        return {}
    common = dict(all=1, start_date=start, end_date=end, shipment_id=numbers, is_cod="2", is_flag="0", org_code="")
    if kind == "dispatch":
        return dict(common, data_type="1", propid_1="1", bill_type_id="32")
    return dict(common, data_type="0", bill_type_id="31", data_status="")


def _project(kind, row):
    if not isinstance(row, dict) or not set(REQUIRED[kind].split()).issubset(row):
        raise ValueError("Yunda detail fields changed")
    projected = {k: row[k] for k in FIELDS[kind].split() if k in row}
    if kind in ("primary_waybill", "primary_cash", "secondary_cash", "customer"):
        remark = str(row.get("remark") or "")
        projected["remark_ids"] = [{"label": k, "value": v} for k, v in _REF.findall(remark)]
        if kind == "primary_waybill" and "测评" in str(row.get("project_parent_name")) + str(row.get("project_sub_name")):
            projected["responsible"] = [dict(name=name, code=code) for name, code in _OWNER.findall(remark)]
    return projected


def message_for(app, query):
    kind = query["report"]
    menu, tab, application = REPORT[kind]
    skip = int(kind not in ("branches", "customer", "secondary_waybill"))
    message = {"menu_code": menu, "template_code": tab, "userId": app.user_id, "APPVALUE": application,
               "model_code_name": "", "interface_skip": skip, "page": query["page"], "rows": query["page_size"],
               **_filters(kind, query)}
    return message


def request_page(app, message, *, interface, basic):
    if message["interface_skip"]:
        menu, tab, application = message["menu_code"], message["template_code"], message["APPVALUE"]
        return interface(app.post("author/dynamicPcTabInterface/selectInterface", {
            "menu_code": menu, "tab_code": tab, "APPVALUE": application, "userId": app.user_id,
            "interface_skip": 1, "message": json.dumps(message, ensure_ascii=False)}))
    return basic(app.post("author/dynamicPcTabBasic/selectFiledsData", message))


def read(app, query, *, interface, basic):
    kind = query["report"]
    message = message_for(app, query)
    if query["page"] == 1:
        columns = {c["field"] for c in app.columns(message)}
        if not set(REQUIRED[kind].split()).issubset(columns):
            raise ValueError("Yunda report columns changed")
    table = request_page(app, message, interface=interface, basic=basic)
    rows = [_project(kind, r) for r in table["rows"]]
    if query["waybills"] and any(str(r.get("shipment_id")) not in query["waybills"] for r in rows):
        raise ValueError("Yunda waybill selection mismatch")
    return {"kind": kind, "page": query["page"], "page_size": query["page_size"], "total": table["total"],
            "dates": [query["start"], query["end"]], "window": query.get("window"), "waybills": query["waybills"], "rows": rows}
