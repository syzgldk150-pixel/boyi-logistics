"""司机结算草稿只读导出。测试中的司机和运单均为虚构。"""

from copy import deepcopy
from io import BytesIO
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

from console.services.finance_delivery_bills import FinanceDeliveryBillsServiceMixin


@pytest.fixture
def data():
    line = {
        "tracking_number": "000012345678901234567", "arrival_date": "2026-10-16", "date_source": "manual",
        "pieces": None, "settlement_weight": "46.01", "entry_source": "manual", "manual_pending": True,
        "delivery_fee": None, "value_added_total": None, "extra_fee": "0.0000", "extra_fee_reason": "",
        "payable_total": None, "to_pay_amount": "1.0000", "ronghui_amount": "888.0000",
        "ronghui_delivery_fee": "88.0000",
        "ronghui_types": [
            {"type": kind, "amount": amount, "count": count, "date": "2026-10-17", "counted": counted}
            for kind, amount, count, counted in [
                ("付派送费", "88", 1, True), ("付仓储费收入", "800", 1, True), ("付回单服务费", "1.2", 1, True),
                ("付派送费折让", "-1.2", 1, True), ("收签收罚款", "-22", 2, False), ("派到付款", "-1", 1, False),
            ]
        ],
    }
    return {
        "driver": {"id": 3, "name": "测试司机"},
        "drafts": [{"id": 7, "revision": 6, "name": "=1+1", "item_count": 1}],
        "pending": [], "manual_pending": [line], "confirmed": [],
        "totals": {"count": 0, "delivery": "0.0000", "value_added": "0.0000", "extra": "0.0000",
                   "payable": "0.0000", "to_pay": "0.0000"},
    }


@pytest.fixture
def app(data):
    service = FinanceDeliveryBillsServiceMixin()
    service._mysql_console_principal = Mock(return_value={"actor_id": "7"})
    service._agent_request = Mock(return_value={"ok": True, "data": data})
    service._send_bytes = Mock()
    service._send_json = Mock()
    return service


def export(app, *, grouped=True, **params):
    query = {"driver_id": "3", "export": "xlsx", "item_count": "1"}
    if grouped:
        query.update(draft_id="7", draft_revision="6")
    query.update(params)
    app._handle_delivery_bills_get(object(), "candidates", {k: [v] for k, v in query.items() if v is not None})


def sheet(app):
    app._send_json.assert_not_called()
    app._send_bytes.assert_called_once()
    _, status, payload, mime = app._send_bytes.call_args.args
    assert status == 200 and mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert app._send_bytes.call_args.kwargs["cache_control"] == "no-store"
    assert app._send_bytes.call_args.kwargs["extra_headers"]["Content-Disposition"].endswith(".xlsx")
    return load_workbook(BytesIO(payload))["司机结算草稿"]


def test_all_pending_draft_no_confirmation_or_write(app, data):
    line = data["manual_pending"][0]
    data["manual_pending"].extend({**line, "tracking_number": f"TEST{i}"} for i in range(110))
    data["drafts"][0]["item_count"] = 111
    before = deepcopy(data)
    export(app, item_count="111")
    app._agent_request.assert_called_once_with(
        "GET", "/internal/v1/admin/finance/delivery-bills/driver-settlements/candidates?driver_id=3&draft_id=7",
        timeout=15, console_principal={"actor_id": "7"},
    )
    assert data == before
    ws = sheet(app)
    assert ws.max_row == 114 and ws.max_column == 17
    assert ws["B2"].data_type == "s" and ws["B2"].value == "=1+1"
    assert ws["C2"].value == line["tracking_number"]
    assert all(ws[f"{key}2"].value == "待填" for key in ("H", "I", "L", "N"))
    assert ws["J2"].value == 0 and ws["M2"].value == 1
    assert ws["A113"].value == "仅已确认合计" and ws["B113"].value == "0 单"
    assert ws["L113"].value == 0 and ws["M113"].value == 0
    assert [c.value for c in ws["O2:Q2"][0]] == [88, 888, "已核对"]
    assert ws["O114"].value == 111 * 88 and ws["P114"].value == 111 * 888
    details = ws.parent["融辉费用明细"]
    assert details.max_row == 1 + 111 * 6
    assert list(details.values)[1:7] == [
        (line["tracking_number"], line["arrival_date"], item["type"], float(item["amount"]),
         item["count"], item["date"], "是" if item["counted"] else "否") for item in line["ronghui_types"]
    ]


def test_ungrouped_mixed_zero_unfilled_and_exempt(app, data):
    line = data["manual_pending"][0]
    line.update(delivery_fee="0.0000", arrival_date=None, settlement_weight=None)
    data["pending"] = [{"tracking_number": "NOT-IN-GRID"}]
    data["confirmed"] = [
        dict(line, tracking_number="AUTO1", manual_pending=False, date_source="arrival", entry_source="automatic",
             arrival_date="2026-10-18", delivery_fee=None, value_added_total="2.5", payable_total="2.5"),
        dict(line, tracking_number="MAN2", manual_pending=False, arrival_date="2026-10-19", date_source="arrival",
             value_added_total="0.0000", payable_total="0.0000", to_pay_amount="0.0000"),
    ]
    data["totals"].update(count=2, value_added="2.5", payable="2.5", to_pay="1")
    export(app, grouped=False, item_count="3", start="2026-10-01", end="2026-10-31")
    assert app._agent_request.call_args.args[1].endswith("&start=2026-10-01&end=2026-10-31&include_ronghui=1")
    ws = sheet(app)
    assert ws.max_row == 6 and ws["B2"].value == "未分组运单"
    assert ws["D2"].value == "待填" and ws["H2"].value == 0 and ws["I2"].value == "待填"
    assert ws["E3"].value == "首次到货日" and ws["H3"].value == "—"
    assert ws["E4"].value == "首次到货日"
    assert ws["N4"].value == "已确认" and ws["L4"].value == 0
    assert ws["I5"].value == ws["L5"].value == 2.5 and ws["M5"].value == 1
    assert ws["P6"].value == 3 * 888 and ws.parent["融辉费用明细"].max_row == 19


@pytest.mark.parametrize("types,settled,status", [
    (None, "30", "未留明细"), ([], None, "无数据"),
    ([{"type": "付仓储费收入", "amount": "5", "count": 1, "date": "", "counted": True}], None, "暂无实结"),
    ([{"type": "付仓储费收入", "amount": "5", "count": 1, "date": "", "counted": True}], "7", "分项不符，待核对"),
])
def test_unsupported_or_incomplete_totals_do_not_turn_into_zero(app, data, types, settled, status):
    data["manual_pending"][0].update(ronghui_types=types, ronghui_delivery_fee=None, ronghui_amount=settled)
    export(app)
    ws = sheet(app)
    assert ws["O2"].value == "—" and ws["Q2"].value == status
    assert ws["P2"].value == (float(settled) if settled is not None else "—")
    assert ws["O4"].value == ws["P4"].value == "待核对"


def test_actual_zero_and_text_type(app, data):
    line = data["manual_pending"][0]
    line.update(ronghui_delivery_fee="0", ronghui_amount="0")
    line["ronghui_types"] = [
        {**line["ronghui_types"][0], "amount": "0"},
        {**line["ronghui_types"][-1], "type": "=1+1"},
    ]
    export(app)
    ws = sheet(app)
    assert all(ws[ref].value == 0 for ref in ("O2", "P2", "O4", "P4"))
    assert ws.parent["融辉费用明细"]["C3"].data_type == "s"


@pytest.mark.parametrize("invalid", [
    {"count": 0}, {"counted": "否"}, {"type": "付仓储费收入"}, {"amount": "NaN"}, {"amount": "777"},
])
def test_invalid_details_do_not_produce_a_misleading_file(app, data, invalid):
    data["manual_pending"][0]["ronghui_types"][0].update(invalid)
    export(app)
    app._send_bytes.assert_not_called()
    assert app._send_json.call_args.args[1] == 502


@pytest.mark.parametrize("params,status", [
    ({"item_count": None}, 400), ({"draft_revision": None}, 400), ({"item_count": "-1"}, 400),
    ({"draft_revision": "5"}, 409), ({"draft_id": "6"}, 409), ({"item_count": "2"}, 409),
])
def test_invalid_or_changed_export(app, params, status):
    export(app, **params)
    app._send_bytes.assert_not_called()
    assert app._send_json.call_args.args[1] == status
    if status == 400:
        app._agent_request.assert_not_called()


def test_empty_and_invalid_response(app, data):
    data["manual_pending"].clear()
    export(app, grouped=False, item_count="0")
    assert "没有可导出" in app._send_json.call_args.args[2]["message"]
    app._agent_request.return_value = {"ok": True, "data": {}}
    export(app)
    assert app._send_json.call_args.args[1] == 502
    app._agent_request.return_value = {"ok": False, "status": 403, "error": {"message": "无权限"}}
    export(app)
    assert app._send_json.call_args.args[1:] == (403, {"ok": False, "error_code": "DELIVERY_BILL_FAILED", "message": "无权限"})
    app._send_bytes.assert_not_called()


def test_export_requires_mysql_session(app):
    app._mysql_console_principal.return_value = None
    export(app)
    app._agent_request.assert_not_called()
    app._send_bytes.assert_not_called()
    assert app._send_json.call_args.args[1] == 403
