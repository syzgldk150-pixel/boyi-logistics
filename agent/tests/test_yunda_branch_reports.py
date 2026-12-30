"""Server-owned Yunda query shapes and response projections, with synthetic report data."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent.tms_runtime import platform_prepay_bills as bills
from agent.tms_runtime import yunda_branch_reports as reports
from shared.finance.yunda_source import BILL_ACTION, REPORTS


def params(report, **extra):
    base = dict(platform="yunda", action=BILL_ACTION, account_id="yunda_default", start="2026-04-01",
                end="2026-04-30", page=1, page_size=200, filters={"report": report})
    return {**base, **extra}


@pytest.mark.parametrize("key", list(REPORTS))
def test_report_template_and_projection(monkeypatch, key):
    requests = []
    number = "TEST_123"
    row = dict.fromkeys(reports.FIELDS[key].split(), "")
    row.update(shipment_id=number, unused="discard", project_parent_name="测评考核",
               remark="单号：CASE_01，运单号：TEST_123，责任分部：测试一分部（1234），不转发其他备注")

    class App:
        user_id = "fixture"

        def __init__(self, session, menu, timeout, application):
            assert menu == reports.REPORT[key][0] and application == reports.REPORT[key][2]
            assert 0 < timeout <= 40

        def columns(self, msg):
            return [{"field": k} for k in row]

        def post(self, path, data):
            message = json.loads(data["message"]) if "message" in data else data
            assert message["template_code"] == reports.REPORT[key][1]
            assert message["page"] == 1 and message["rows"] == 200
            requests.append((path, message))
            table = {"rows": [row], "total": "1"}
            if key in ("secondary_waybill", "customer", "branches"):
                assert path.endswith("/selectFiledsData")
                return table
            assert path.endswith("/selectInterface")
            return {"rows": {"success": True, "dataMap": json.dumps(table)}}

    session = SimpleNamespace(close=lambda: None)
    broker = SimpleNamespace(open_capability_session=lambda *args, **kw: session)
    monkeypatch.setattr(bills, "_Appept", App)
    monkeypatch.setattr(bills, "get_session_broker", lambda profile: broker)
    monkeypatch.setattr(bills, "_session_profile", lambda *args: "test-bound")
    extra = {"waybills": [number]} if key in ("dispatch", "secondary_bill", "send") else {}
    response = asyncio.run(bills.platform_prepay_bills_async(params(key, **extra), 70))
    result, msg = response["rows"][0], requests[0][1]
    assert response["action"] == BILL_ACTION and response["kind"] == key
    assert response["dates"] == ["2026-04-01", "2026-04-30"] and response["total"] == 1
    assert "unused" not in result and "remark" not in result and "其他备注" not in str(result)
    if key == "primary_waybill":
        assert result["remark_ids"] == [{"label":"单号", "value":"CASE_01"}, {"label":"运单号", "value":number}]
        assert result["responsible"] == [{"name":"测试一分部", "code":"1234"}]
        assert msg["timeType"] == "1" and msg["endTime"].endswith("23:59:59")
    if key in ("primary_cash", "secondary_cash"):
        assert msg["sub_data_display"] == ("21" if key == "secondary_cash" else "")
    if key == "secondary_bill":
        assert msg["start_enter_time"] == msg["end_enter_time"] == msg["date_type"] == ""
        assert msg["way_bill"] == number
    if key in ("dispatch", "send"):
        assert msg["bill_type_id"] == ("32" if key == "dispatch" else "31")
        assert msg["shipment_id"] == number
    if key == "secondary_waybill":
        assert msg["branch_code_lb"] == "21"


def test_reject_wrong_scope_window_or_unbounded_options():
    window = ["2026-04-02 00:00:00", "2026-04-02 23:59:59"]
    batch = params("secondary_waybill", filters={"report":"secondary_waybill","window":window})
    query = bills.validate_query(batch)
    assert reports._filters("secondary_waybill", query)["end_time"] == window[1]
    for data in [
        params("send", waybills=["A","A"]), params("send", waybills=["INVALID SPACE"]),
        params("dispatch", waybills=[f"TEST_{i}" for i in range(51)]), params("primary_cash", waybills=["ONE"]),
        params("secondary_bill", end="2026-04-25"), params("branches", page_size=50), params("random"),
        params("customer", filters={"report":"customer","window":window}),
        params("secondary_cash", filters={"report":"secondary_cash", "sub_data_display":"78"}),
        params("primary_waybill", account_id="different"), params("secondary_bill", page=0),
        dict(batch, filters={"report":"secondary_waybill","window":window[::-1]}),
        dict(batch, filters={"report":"secondary_waybill","window":[window[0], "2026-05-01 00:00:00"]}),
    ]:
        with pytest.raises(bills.PlatformBillError):
            bills.validate_query(data)


def test_reject_unexpected_rows_schema_or_account_change(monkeypatch):
    query = bills.validate_query(params("send", waybills=["TEST_001"]))
    app = SimpleNamespace(user_id="fixture", columns=lambda _: [{"field":"shipment_id"}],
                          post=lambda *args: {"total": 1, "rows": [{"shipment_id":"OTHER_01"}]})
    with pytest.raises(ValueError, match="selection"):
        reports.read(app, query, interface=lambda x: x, basic=lambda x: x)
    app.columns = lambda _: []
    with pytest.raises(ValueError, match="columns"):
        reports.read(app, query, interface=lambda x: x, basic=lambda x: x)
    profiles = iter(["before", "after"])
    monkeypatch.setattr(bills, "_session_profile", lambda *a: next(profiles))
    monkeypatch.setattr(bills, "yunda_bills", lambda *args, **kw: {"rows":[]})
    with pytest.raises(bills.PlatformBillError, match="变更"):
        asyncio.run(bills.platform_prepay_bills_async(params("primary_cash"), 70))
