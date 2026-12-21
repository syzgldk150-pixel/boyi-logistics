"""Agent API for 财务 → 派件账单 (agent/agent/delivery_bills_api.py) with fake providers. 数据虚构。"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.delivery_bills_api import create_delivery_bills_router
from shared.finance.delivery_bill_repository import DeliveryBillsMixin
from shared.finance.delivery_bills import parse_rule_form
from shared.finance.errors import FinanceError

BASE = "/internal/v1/admin/finance/delivery-bills"


class FakeFinance:
    def __init__(self):
        self.items: dict[str, dict] = {}
        self.confirmed_rows: list[dict] = []
        segments = [{"from": "0", "first_weight": "30", "first_price": "10", "extra_price": "0.5"}]
        content = parse_rule_form({"effective_from": "2026-11-01", "segments": segments, "rounding": "exact"})["content"]
        self.rules = [{"id": 5, "effective_from": "2026-11-01", "status": "active", "content": content,
                       "segments": segments, "rounding": "exact",
                       "revision": 1, "note": None, "created_by": "超管", "created_at": "2026-11-24 10:00:00",
                       "confirmed_count": 0}]

    def delivery_settings(self):
        return {"include_types": [], "exclude_types": [],
                "value_added_types": ["付上楼费收入", "付卸货费"], "no_fee_methods": ["自提"], "revision": 1}

    def delivery_rules(self):
        return [dict(rule) for rule in self.rules]

    def delivery_items(self, codes, *, include_settlement_details=False):
        items = {code: dict(self.items[code]) for code in codes if code in self.items}
        for item in items.values():
            if include_settlement_details:
                item.setdefault("ronghui_types", None)
            else:
                item.pop("ronghui_types", None)
        return items

    def confirm_delivery_bills(self, rows, *, request_id, actor):
        self.confirmed_rows.extend(rows)
        for row in rows:
            self.items[row["tracking_number"]] = {"status": "confirmed", "delivery_fee": row["delivery_fee"],
                                                  "arrival_date": row["arrival_date"], "date_source": row["date_source"],
                                                  "delivery_rule_id": row["delivery_rule_id"], "delivery_steps": [],
                                                  "payable_total": row["payable_total"], "ronghui_amount": row["ronghui_amount"],
                                                  "value_added_total": row["value_added_total"], "revision": 1, "lines": [],
                                                  "extra_fee": row["extra_fee"], "driver_id": row["driver_id"]}
        return {"results": [{"tracking_number": row["tracking_number"], "ok": True} for row in rows],
                "succeeded": len(rows), "failed": 0}

    def delivery_driver_names(self, *, require_active=None):
        if require_active is not None:
            driver = next((d for d in self.delivery_drivers() if d["id"] == require_active), None)
            DeliveryBillsMixin._check_driver(driver, active=True)
        return {3: "张师傅"}

    def delivery_drivers(self):
        return [{"id": 3, "name": "张师傅", "status": "active"}]

    def assign_delivery_drivers(self, rows, driver_id, *, request_id, actor):
        self.assigned = [(row["tracking_number"], driver_id) for row in rows]
        for row in rows:
            item = self.items.setdefault(row["tracking_number"], {"status": "open", "revision": 0, "lines": []})
            item.update(driver_id=driver_id, revision=item["revision"] + 1)
        return {"results": [{"tracking_number": row["tracking_number"], "ok": True} for row in rows],
                "succeeded": len(rows), "failed": 0}

    def save_delivery_extra_fee(self, row, payload, *, request_id, actor):
        item = self.items.setdefault(row["tracking_number"], {"status": "open", "revision": 0, "lines": []})
        item.update(extra_fee=payload["amount"], extra_fee_reason=payload["reason"], revision=item["revision"] + 1)
        self.extra = (row["tracking_number"], payload)
        return {"tracking_number": row["tracking_number"], "revision": item["revision"]}

    def create_delivery_rule(self, form, *, request_id, actor):
        raise AssertionError("super administrator check must run first")


def settlement_rows():
    def row(code, kind, money, weight="45.5"):
        return {"BILL_CODE": code, "BALANCE_TYPE": kind, "BALANCE_CUR_MONEY": money, "BALANCE_DATE": "2026-11-05 08:00:00",
                "SETTLEMENT_WEIGHT": weight, "PIECE_NUMBER": "2", "BL_DEL": "否"}
    return [row("R001", "付派送费", "40.5"), row("R001", "付回单服务费", "3"),
            {**row("R001", "付上楼费收入", "12"), "BALANCE_DATE": "2026-12-20"},
            row("R002", "付派送费", "18", "20")]


@pytest.fixture
def setup():
    finance = FakeFinance()
    state = {"settlement_error": None, "reads": []}

    async def settlement_reader(codes, actor, *, method_check_codes):
        state["checks"] = method_check_codes
        state["reads"].append(list(codes))
        if state["settlement_error"]:
            raise FinanceError("DELIVERY_SETTLEMENT_UNAVAILABLE", state["settlement_error"], http_status=502)
        methods = state.get("methods", {"R002": {"delivery_method": "自提"}})
        return {"rows": [r for r in state.get("rows", settlement_rows()) if r["BILL_CODE"] in codes],
                "delivery_methods": {code: methods[code] for code in method_check_codes if code in methods},
                "fetched_at": "2026-12-28 12:00:00"}

    def arrivals_reader(start, end, through):
        if state.get("empty_arrivals"):
            return {"arrivals": [], "known": ["OLD"], "missing_dates": [start.isoformat()]}
        return {"arrivals": [{"tracking_number": "R001", "arrival_date": "2026-11-04", "goods_name": "家具", "delivery_method": "派送"},
                             {"tracking_number": "R002", "arrival_date": "2026-11-04", "goods_name": "百货", "delivery_method": "自提"},
                             {"tracking_number": "R003", "arrival_date": "2026-11-05", "goods_name": "床垫", "delivery_method": "派送"}],
                "known": ["R001", "R002", "R003"], "missing_dates": []}

    def code_arrivals_reader(codes, through):
        state["code_reads"] = (list(codes), through.isoformat())
        rows = {"R001": "2026-11-02", "R002": "2026-11-04", "R010": "2026-01-12", **state.get("dates", {})}
        found = [{"tracking_number": code, "arrival_date": rows[code], "goods_name": "",
                  "delivery_method": state.get("arrival_methods", {}).get(code, "派送")}
                 for code in codes if code in rows and code not in state.get("no_arrival", ())]
        return {"arrivals": found, "known": sorted(item["tracking_number"] for item in found), "missing_dates": []}

    def super_admin(request):
        raise PermissionError("super administrator required")

    app = FastAPI()
    app.include_router(create_delivery_bills_router(
        finance_provider=lambda: finance, arrivals_reader=arrivals_reader, settlement_reader=settlement_reader,
        code_arrivals_reader=code_arrivals_reader,
        admin_provider=lambda request: SimpleNamespace(actor_id="7", display_name="会计", roles=("admin",)),
        super_admin_provider=super_admin))
    return TestClient(app, raise_server_exceptions=False), finance, state


def query(client):
    response = client.get(f"{BASE}?start=2026-11-01&end=2026-11-30")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_query_composes_settled_rows_and_confirms_server_rows_only(setup):
    client, finance, state = setup
    bill = query(client)
    assert state["reads"] == [["R001", "R002", "R003"]]
    assert state["checks"] == ["R002"]
    assert "settlement_window" not in bill
    assert [row["tracking_number"] for row in bill["rows"]] == ["R001", "R002"]
    assert bill["summary"]["unsettled_count"] == 1 and bill["rows"][0]["ronghui_amount"] == "55.5000"
    row = bill["rows"][0]
    # 增值费取融辉结算的上楼费；回单服务费是其他收入；自提单 R002 不算派送费、照样能确认。
    assert row["value_added_total"] == "12.0000" and row["other_income"] == "3.0000"
    assert row["payable_total"] == "29.7500"
    pickup = bill["rows"][1]
    assert pickup["no_delivery_fee"] and pickup["delivery_fee"] is None and pickup["can_confirm"]
    assert pickup["payable_total"] == "0.0000"
    stale = client.post(f"{BASE}/confirm", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                                                  "items": [{"tracking_number": "R001", "fingerprint": "tampered"}]}).json()["data"]
    assert stale["failed"] == 1 and stale["results"][0]["error_code"] == "DELIVERY_BILL_CHANGED" and not finance.confirmed_rows
    done = client.post(f"{BASE}/confirm", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                                                "items": [{"tracking_number": "r001", "fingerprint": row["fingerprint"]}]}).json()["data"]
    assert done["succeeded"] == 1 and finance.confirmed_rows[0]["ronghui_amount"] == "55.5000"
    assert finance.confirmed_rows[0]["delivery_rule_id"] == 5
    assert done["bill"]["rows"][0]["status"] == "confirmed" and done["bill"]["snapshot_id"] == bill["snapshot_id"]
    missing = client.post(f"{BASE}/confirm", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                                                   "items": [{"tracking_number": "R003", "fingerprint": "f"}]})
    assert missing.status_code == 409 and missing.json()["error"]["code"] == "DELIVERY_BILL_NOT_IN_SNAPSHOT"


def test_pickup_changed_to_delivery_uses_first_arrival_and_verified_method(setup):
    client, finance, state = setup
    state.update(arrival_methods={"R002": "自提"}, methods={"R002": {"delivery_method": "派送"}})
    finance.rules.append({**finance.rules[0], "id": 6, "effective_from": "2026-11-05"})
    monthly = query(client)
    scanned = client.post(f"{BASE}/query", json={"codes": ["R002", "R001", "R002"]}).json()["data"]
    assert state["checks"] == ["R002"]
    row = scanned["rows"][0]
    assert row["fingerprint"] == monthly["rows"][1]["fingerprint"]
    assert row["date_source"] == "arrival" and row["arrival_date"] == "2026-11-04"
    assert row["delivery_method"] == "派送" and not row["no_delivery_fee"] and row["can_confirm"]
    assert row["delivery_rule_id"] == 5 and row["delivery_fee"] == row["payable_total"] == "10.0000"
    assert row["ronghui_delivery_fee"] == "18.0000" and scanned["summary"]["payable_total"] == "39.7500"
    assert "自提" in row["delivery_steps"][0] and "派送" in row["delivery_steps"][0]
    result = client.post(f"{BASE}/confirm", json={"request_id": "x", "snapshot_id": scanned["snapshot_id"],
                         "items": [{"tracking_number": "R002", "fingerprint": row["fingerprint"]}]}).json()["data"]
    saved = result["bill"]["rows"][0]
    assert saved["delivery_fee"] == "10.0000" and not saved["no_delivery_fee"]
    assert len(state["reads"]) == 2  # 同一快照确认时不再查平台。


@pytest.mark.parametrize("detail", [{}, {"R002": {"error": "融辉配送方式查询失败。"}},
                                    {"R002": {"delivery_method": " "}}])
def test_pickup_recheck_failure_blocks_only_that_waybill(setup, detail):
    client, _, state = setup
    state["methods"] = detail
    bill = query(client)
    normal, blocked = bill["rows"]
    assert normal["can_confirm"] and bill["summary"]["payable_total"] == normal["payable_total"]
    assert blocked["ronghui_delivery_fee"] == "18.0000" and "配送方式" in blocked["problems"][0]
    assert not blocked["no_delivery_fee"] and not blocked["can_confirm"]
    assert blocked["delivery_fee"] is blocked["payable_total"] is None


def test_pickup_change_cannot_use_a_later_rule_or_overwrite_confirmation(setup):
    client, finance, state = setup
    state.update(arrival_methods={"R002": "自提"}, methods={"R002": {"delivery_method": "派送"}})
    finance.rules[0]["effective_from"] = "2026-11-05"
    row = query(client)["rows"][1]
    assert row["delivery_method"] == "派送" and not row["no_delivery_fee"]
    assert not row["can_confirm"] and row["payable_total"] is None and "规则" in row["problems"][0]
    finance.items["R002"] = {"status": "confirmed", "delivery_fee": None, "delivery_rule_id": None,
                             "payable_total": "0", "ronghui_amount": "18", "value_added_total": "0", "revision": 1}
    written = []

    def refresh(rows, **kwargs):
        written.extend(rows)
        return {r["tracking_number"]: {"ok": True} for r in rows}

    finance.refresh_delivery_bills = refresh
    finance.rules[0]["effective_from"] = "2026-11-04"
    saved = query(client)["rows"][1]
    assert saved["payable_total"] == "0.0000" and "确认时" in saved["problems"][0] and not written
    body = {"request_id": "r", "codes": ["R002"]}
    state["methods"] = {}
    assert client.post(f"{BASE}/refresh", json=body).json()["data"]["failed"] == 1 and not written
    state["methods"] = {"R002": {"delivery_method": "派送"}}
    assert client.post(f"{BASE}/refresh", json=body).json()["data"]["refreshed"] == 1
    assert len(written) == 1 and written[0]["delivery_fee"] == "10.0000"


def test_query_by_codes_ignores_dates_and_keeps_upload_order(setup, monkeypatch):
    import agent.delivery_bills_api as api
    monkeypatch.setattr(api, "_today", lambda: __import__("datetime").date(2026, 12, 28))
    client, finance, state = setup
    # 日期给了也不看：R001、R002 的到货表日期不在 11-15，照样列出。
    response = client.post(f"{BASE}/query", json={"start": "2026-11-15", "end": "2026-11-15",
                                                   "codes": ["r002", "R001", "R404"]})
    assert response.status_code == 200, response.text
    bill = response.json()["data"]
    assert state["code_reads"] == (["R002", "R001", "R404"], "2026-12-28")
    assert state["reads"][-1] == ["R002", "R001", "R404"]
    assert bill["by_codes"] and bill["settlement_read"]
    assert bill["rows"][1]["value_added_total"] == "12.0000"
    assert (bill["start"], bill["end"]) == ("2026-11-02", "2026-11-04")
    assert [row["tracking_number"] for row in bill["rows"]] == ["R002", "R001"]
    assert bill["codes"]["count"] == 3 and [item["tracking_number"] for item in bill["codes"]["absent"]] == ["R404"]
    assert "每日到货表" in bill["codes"]["absent"][0]["reason"]
    row = bill["rows"][1]
    done = client.post(f"{BASE}/confirm", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                                                "items": [{"tracking_number": "R001", "fingerprint": row["fingerprint"]}]}).json()["data"]
    assert [item["tracking_number"] for item in done["bill"]["rows"]] == ["R002", "R001"]  # 确认后仍只看上传的单
    assert done["bill"]["codes"]["count"] == 3

    reads = len(state["reads"])
    none = client.post(f"{BASE}/query", json={"codes": ["R404"]}).json()["data"]
    assert none["settlement_read"] and len(state["reads"]) == reads + 1
    assert state["reads"][-1] == state["checks"] == ["R404"]
    assert none["start"] is None and none["end"] is None
    assert none["rows"] == [] and none["codes"]["absent"][0]["tracking_number"] == "R404"

    bad = client.post(f"{BASE}/query", json={"codes": ["R 1"]})
    assert bad.status_code == 400
    extra = client.post(f"{BASE}/query", json={"codes": [], "x": 1})
    assert extra.status_code == 400
    no_dates = client.post(f"{BASE}/query", json={"codes": []})
    assert no_dates.status_code == 400  # 没有单号就按日期查，日期必填


def test_historical_only_and_mixed_scan_use_fee_date_and_keep_ownership(setup):
    client, finance, state = setup
    state["no_arrival"] = ["R001"]
    state["methods"] = {"R001": {"delivery_method": "派送"}}
    finance.rules.append({**finance.rules[0], "id": 6, "effective_from": "2026-11-06", "value_added": []})
    for codes in (["R001"], ["R001", "R002", "R001"]):
        bill = client.post(f"{BASE}/query", json={"codes": codes, "preview_driver_id": 3}).json()["data"]
        assert state["checks"] == ["R001"]
        assert state["reads"][-1] == list(dict.fromkeys(codes))
        assert bill["missing_in_arrival"] == [] and bill["codes"]["absent"] == []
        assert bill["summary"]["arrival_count"] == len(set(codes)) - 1
        assert bill["summary"]["settled_count"] == len(set(codes))
        row = bill["rows"][0]
        assert row["tracking_number"] == "R001" and row["driver_id"] is None
        assert row["arrival_date"] == "2026-11-05" and row["date_source"] == "settlement"
        assert row["delivery_rule_id"] == 5 and row["value_added_total"] == "12.0000"
        assert row["payable_total"] == "29.7500" and row["ronghui_delivery_fee"] == "40.5000"
        assert bill["end"] == "2026-11-05"
    assert bill["rows"][1]["date_source"] == "arrival" and bill["start"] == "2026-11-04"
    assert bill["summary"]["payable_total"] == "39.7500"
    for action, extra in (("assign", {"driver_id": 3}), ("confirm", {})):
        result = client.post(f"{BASE}/{action}", json={"request_id": "test", "snapshot_id": bill["snapshot_id"],
                             "items": [{"tracking_number": "R001", "fingerprint": row["fingerprint"]}], **extra}).json()["data"]
        assert result["succeeded"] == 1
        row = result["bill"]["rows"][0]
        assert row["driver_id"] == 3 and row["date_source"] == "settlement"
    assert row["status"] == "confirmed"
    state["no_arrival"] = []
    state["methods"] = {}
    saved = client.post(f"{BASE}/query", json={"codes": ["R001"]}).json()["data"]["rows"][0]
    assert (saved["arrival_date"], saved["date_source"]) == ("2026-11-05", "settlement")


@pytest.mark.parametrize("historical", [False, True])
def test_split_delivery_fee_prices_one_waybill_and_keeps_first_pricing_day(setup, historical):
    client, finance, state = setup
    fee = {**settlement_rows()[0], "BALANCE_CUR_MONEY": "30", "BALANCE_ORDER": "base"}
    # 补结先返回，且已经跨过规则变更日。重量的文本精度不同，实际重量相同。
    state["rows"] = [
        {**fee, "BALANCE_CUR_MONEY": "1.25", "BALANCE_DATE": "2026-12-01",
         "SETTLEMENT_WEIGHT": "45.50", "BALANCE_ORDER": "extra"},
        fee,
        {**fee, "BALANCE_TYPE": "付到付款手续费", "BALANCE_CUR_MONEY": "2.30", "BALANCE_ORDER": "service"},
        {**fee, "BALANCE_TYPE": "派到付款", "BALANCE_CUR_MONEY": "-100", "BALANCE_ORDER": "cod"},
        {**fee, "BL_DEL": "是", "SETTLEMENT_WEIGHT": "90", "BALANCE_DATE": "2026-10-10", "BALANCE_ORDER": "deleted"},
    ]
    if historical:
        state.update(no_arrival=["R001"], methods={"R001": {"delivery_method": "派送"}})
    finance.rules.append({**finance.rules[0], "id": 6, "effective_from": "2026-11-06"})
    day, source = ("2026-11-05", "settlement") if historical else ("2026-11-02", "arrival")
    bill = client.post(f"{BASE}/query", json={"codes": ["R001"], "preview_driver_id": 3}).json()["data"]
    row, = bill["rows"]
    assert not bill["missing_in_arrival"] and row["can_confirm"] and not row["problems"]
    assert (row["arrival_date"], row["date_source"], row["settled_on"]) == (day, source, "2026-11-05")
    assert (row["settlement_weight"], row["pieces"], row["delivery_rule_id"]) == ("45.5000", 2, 5)
    assert row["ronghui_delivery_fee"] == "31.2500" and row["ronghui_types"][0]["count"] == 2
    assert row["ronghui_amount"] == "33.5500" and row["other_income"] == "2.3000"
    assert row["delivery_fee"] == row["payable_total"] == "17.7500" and row["to_pay_amount"] == "100.0000"
    assert bill["summary"]["settled_count"] == 1 and bill["summary"]["payable_total"] == "17.7500"
    manual = client.post(f"{BASE}/query", json={"codes": ["R001"], "manual_pricing": True}).json()["data"]
    line, = manual["manual_rows"]
    assert (line["arrival_date"], line["date_source"]) == (day, source)
    assert line["ronghui_delivery_fee"] == "31.2500" and line["delivery_fee"] is None
    for action, extra in (("assign", {"driver_id": 3}), ("confirm", {})):
        result = client.post(f"{BASE}/{action}", json={"request_id": "test", "snapshot_id": bill["snapshot_id"],
                             "items": [{"tracking_number": "R001", "fingerprint": row["fingerprint"]}], **extra}).json()["data"]
        assert result["succeeded"] == 1
        row, = result["bill"]["rows"]
    saved, = finance.confirmed_rows
    assert saved["ronghui_delivery_fee"] == "31.2500" and saved["payable_total"] == "17.7500"


def test_missing_arrival_blocks_unreliable_detail_but_keeps_other_rows(setup):
    client, finance, state = setup
    state["no_arrival"] = ["R001"]
    state["methods"] = {"R001": {"error": "融辉运单详情查询失败，请重试。"}}
    for rows, reason in ((settlement_rows(), "查询失败"),
                         (settlement_rows() + [{**settlement_rows()[0], "BALANCE_DATE": ""}], "结算日期"),
                         ([{**r, "BALANCE_DATE": "2026-11-05 25:61:00"} for r in settlement_rows()], "结算日期"),
                         ([{**r, "BALANCE_DATE": "2026-02-30"} for r in settlement_rows()], "结算日期")):
        state["rows"] = rows
        bill = client.post(f"{BASE}/query", json={"codes": ["R001", "R002"]}).json()["data"]
        assert [r["tracking_number"] for r in bill["rows"]] == ["R002"]
        assert reason in bill["missing_in_arrival"][0]["reason"]
    failed = client.post(f"{BASE}/refresh", json={"request_id": "x", "codes": ["R001", "R010"]}).json()["data"]
    assert failed["failed"] == failed["skipped"] == 1
    assert "结算日期" in failed["results"][0]["message"] and "尚未结算" in failed["results"][1]["message"]
    state["rows"] = settlement_rows()
    state["methods"] = {"R001": {"delivery_method": "自提"}}
    row = client.post(f"{BASE}/query", json={"codes": ["R001"]}).json()["data"]["rows"][0]
    assert row["can_confirm"] and row["no_delivery_fee"] and row["payable_total"] == "12.0000"
    state["methods"]["R001"]["delivery_method"] = "派送"
    state["rows"][0]["SETTLEMENT_WEIGHT"] = None
    blocked = client.post(f"{BASE}/query", json={"codes": ["R001"]}).json()["data"]["rows"][0]
    assert not blocked["can_confirm"] and "缺少结算重量" in blocked["problems"][0]
    state["rows"] = settlement_rows()
    finance.rules.clear()
    row = client.post(f"{BASE}/query", json={"codes": ["R001"]}).json()["data"]["rows"][0]
    assert row["ronghui_amount"] == "55.5000" and row["value_added_total"] == "12.0000"
    assert not row["can_confirm"] and row["delivery_fee"] is None and row["payable_total"] is None


def test_scan_preview_uses_arrival_and_driver_until_assigned_and_confirmed(setup):
    client, finance, state = setup
    state["dates"] = {"R001": "2026-11-06", "R002": "2026-11-07"}
    for number, day, price in [(6, "2026-06-08", "28"), (7, "2026-11-07", "19")]:
        form = {"effective_from": day, "rounding": "exact", "segments": [
            {"from": "0", "first_weight": "60", "first_price": price, "extra_price": "0.3"}]}
        finance.rules.append({**form, "driver_id": 3, "status": "active", "id": number, "revision": 1,
                              "content": parse_rule_form(form)["content"], "value_added": []})
    codes = ["R001", "R002"]
    bill = client.post(f"{BASE}/query", json={"codes": codes, "preview_driver_id": 3}).json()["data"]
    assert bill["preview_driver_id"] == 3
    assert [(r["driver_id"], r["delivery_rule_id"], r["delivery_fee"], r["value_added_total"])
            for r in bill["rows"]] == [(None, 6, "28.0000", "0.0000"), (None, 7, "19.0000", "0.0000")]
    assert [r["delivery_rule_effective_from"] for r in bill["rows"]] == ["2026-06-08", "2026-11-07"]
    assert not finance.items and not hasattr(finance, "assigned")

    def selection(current):
        return {"request_id": "x", "snapshot_id": current["snapshot_id"],
                "items": [{"tracking_number": r["tracking_number"], "fingerprint": r["fingerprint"]}
                          for r in current["rows"]]}

    assert client.post(f"{BASE}/confirm", json=selection(bill)).json()["data"]["failed"] == 2
    assert client.post(f"{BASE}/assign", json={**selection(bill), "driver_id": 4}).status_code == 400
    assert not finance.confirmed_rows and not finance.items
    extra = {"request_id": "x", "snapshot_id": bill["snapshot_id"], "tracking_number": "R001",
             "fingerprint": bill["rows"][0]["fingerprint"], "amount": "3.50", "reason": "搬运"}
    bill = client.post(f"{BASE}/extra-fee", json=extra).json()["data"]["bill"]
    assert bill["rows"][0]["driver_id"] is None and bill["rows"][0]["payable_total"] == "31.5000"
    assigned = client.post(f"{BASE}/assign", json={**selection(bill), "driver_id": 3}).json()["data"]["bill"]
    saved = client.post(f"{BASE}/confirm", json=selection(assigned)).json()["data"]["bill"]
    for result in [assigned, saved]:
        assert [r["driver_id"] for r in result["rows"]] == [3, 3]
        assert [r["payable_total"] for r in result["rows"]] == ["31.5000", "19.0000"]
        assert result["summary"]["payable_total"] == bill["summary"]["payable_total"] == "50.5000"
    assert len(finance.confirmed_rows) == 2 and state["reads"] == [codes]


def test_scan_preview_validates_driver_and_preserves_saved_owner(setup):
    client, finance, _ = setup
    payload = {"codes": ["R001", "R002"], "preview_driver_id": 3}
    for invalid in (True, None, 0, "bad"):
        assert client.post(f"{BASE}/query", json={**payload, "preview_driver_id": invalid}).status_code == 400
    assert client.post(f"{BASE}/query", json={"preview_driver_id": 3}).status_code == 400
    assert client.post(f"{BASE}/query", json={**payload, "preview_driver_id": 99}).status_code == 404
    finance.delivery_drivers = lambda: [{"id": 3, "name": "张师傅", "status": "disabled"}]
    assert client.post(f"{BASE}/query", json=payload).status_code == 409
    finance.delivery_drivers = lambda: [{"id": 3, "name": "张师傅", "status": "active"}]
    finance.rules.append({**finance.rules[0], "driver_id": 3, "id": 8})
    finance.items["R001"] = {"status": "open", "driver_id": 4, "revision": 1}
    finance.items["R002"] = {"status": "confirmed", "driver_id": None, "delivery_rule_id": 5, "revision": 2,
                             "delivery_fee": "9", "payable_total": "9", "ronghui_amount": "18"}
    bill = client.post(f"{BASE}/query", json=payload).json()["data"]
    assert [(r["driver_id"], r["delivery_rule_id"], r["delivery_fee"]) for r in bill["rows"]] == [
        (4, 5, "17.7500"), (None, 5, "9.0000")]
    attempted = client.post(f"{BASE}/assign", json={"request_id": "x", "driver_id": 3, "snapshot_id": bill["snapshot_id"],
                            "items": [{"tracking_number": "R001", "fingerprint": bill["rows"][0]["fingerprint"]}]})
    assert attempted.json()["data"]["results"][0]["error_code"] == "DELIVERY_DRIVER_MISMATCH"
    assert finance.items["R001"]["driver_id"] == 4 and not hasattr(finance, "assigned")


def test_manual_value_added_endpoints_are_gone(setup):
    client, _finance, _state = setup
    bill = query(client)
    for path in ("fees/prepare", "fees/compute", "fees/save"):
        response = client.post(f"{BASE}/{path}", json={"snapshot_id": bill["snapshot_id"], "tracking_number": "R001"})
        assert response.status_code in (404, 405)


def test_super_admin_only_rules_and_failures_are_explained(setup):
    client, _finance, state = setup
    assert client.post(f"{BASE}/rules", json={"request_id": "x", "effective_from": "2026-12-01"}).status_code == 500
    segments = [{"from": "0", "first_weight": "1", "first_price": "5", "extra_price": "1"},
                {"from": "50", "first_weight": "50", "first_price": "30", "extra_price": "0.5"}]
    trial = client.post(f"{BASE}/rules/trial", json={"rule": {"segments": segments, "rounding": "ceil_kg"},
                                                      "settlement_weight": "120.2"}).json()["data"]
    assert trial["amount"] == "65.50"
    assert trial["examples"][1] == [{"weight": "50", "amount": "30.00"}]
    # Without a weight the trial only returns each segment's example amounts (the editor's “算出来” column).
    examples_only = client.post(f"{BASE}/rules/trial", json={"rule": {"segments": segments, "rounding": "exact"}}).json()["data"]
    assert examples_only == {"examples": [[{"weight": "0", "amount": "5.00"}, {"weight": "49", "amount": "53.00"}],
                                          [{"weight": "50", "amount": "30.00"}]]}
    rules = client.get(f"{BASE}/rules").json()["data"]["rules"]
    assert rules[0]["description"] == "0 公斤以上：起步价 10 元（含 30 公斤），超出每公斤 0.5 元；超出部分按实际重量；正好在分界按下一段算"
    assert rules[0]["examples"] == [[{"weight": "0", "amount": "10.00"}]]
    expired = client.post(f"{BASE}/revoke", json={"request_id": "x", "snapshot_id": "nope", "tracking_number": "R001",
                                                  "expected_revision": 1})
    assert expired.status_code == 409 and expired.json()["error"]["code"] == "DELIVERY_SNAPSHOT_EXPIRED"
    too_long = client.get(f"{BASE}?start=2026-10-01&end=2026-11-30")
    assert too_long.status_code == 400
    state["settlement_error"] = "融辉账号登录已失效"
    failed = client.get(f"{BASE}?start=2026-11-01&end=2026-11-30")
    assert failed.status_code == 502 and "登录已失效" in failed.json()["error"]["message"]


def test_station_arrivals_for_codes_takes_first_date_per_code(monkeypatch):
    import datetime as dt

    from tools import daily_sign_store as store

    queries = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params):
            queries.append((sql, params))
            self.sql = sql

        def fetchall(self):
            if "DISTINCT business_date" in self.sql:
                return [{"business_date": dt.date(2026, 11, 13)}, {"business_date": dt.date(2026, 11, 15)}]
            return [{"tracking_number": "r00024795592", "business_date": dt.date(2026, 11, 15), "goods_name": "家具",
                     "package_type": "", "delivery_method": "派送"},
                    {"tracking_number": "R00024795592", "business_date": dt.date(2026, 11, 13), "goods_name": "家具",
                     "package_type": "", "delivery_method": "派送"}]

    class Connection:
        def cursor(self):
            return Cursor()

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(store, "ensure_daily_sign_tables", lambda: None)
    monkeypatch.setattr(store, "_daily_sign_connect", lambda: Connection())
    result = store.list_station_arrivals_for_codes(["R00024795592", "R1"], through=dt.date(2026, 11, 29))
    assert result["arrivals"] == [{"tracking_number": "R00024795592", "arrival_date": "2026-11-13", "goods_name": "家具",
                                   "package_type": "", "delivery_method": "派送"}]
    assert result["known"] == ["R00024795592"] and result["missing_dates"] == []
    assert "i.destination_station =" not in queries[0][0]
    ranged = store.list_station_arrivals(dt.date(2026, 11, 1), dt.date(2026, 11, 30), through=dt.date(2026, 11, 30))
    assert "i.destination_station =" not in queries[2][0] and len(ranged["arrivals"]) == 1
    assert queries[0][1][-2:] == ("R00024795592", "R1") and "IN (%s,%s)" in queries[0][0]
    assert store.list_station_arrivals_for_codes([], through=dt.date(2026, 11, 29))["arrivals"] == []


def test_driver_draft_endpoints(setup):
    client, finance, _ = setup
    for action, method in (("driver-manual", "add_manual_delivery"), ("driver-edits", "edit_delivery_candidates")):
        setattr(finance, method, lambda data, request_id, actor: {"data": data, "request_id": request_id})
        assert client.post(f"{BASE}/{action}", json={"request_id": "abc", "driver_id": 3}).json()["data"] == {
            "request_id": "abc", "data": {"driver_id": 3}}
    for suffix in ("effective-date", "effective-date/preview"):
        assert client.post(f"{BASE}/rules/1/{suffix}", json={}).status_code == 500
    finance.change_delivery_draft = lambda data, request_id, actor: {"data": data, "request_id": request_id}
    body = {"driver_id": 3, "action": "create", "name": "测试月"}
    assert client.post(f"{BASE}/driver-drafts", json={**body, "request_id": "abc"}).json()["data"] == {
        "data": body, "request_id": "abc"}
    finance.driver_settlement_candidates = lambda driver, first, last, draft: {"id": draft, "driver": driver}
    assert client.get(f"{BASE}/driver-settlements/candidates?driver_id=3&draft_id=7").json()["data"] == {"id": 7, "driver": 3}
    assert client.get(f"{BASE}/driver-settlements/candidates?driver_id=3&draft_id=0").status_code == 400
    # 夹具里的普通管理员没有退回未付款结算单的权限。
    finance.change_driver_settlement = lambda *args, **kwargs: {"unexpected": True}
    assert client.post(f"{BASE}/driver-settlements/1/edit", json={"expected_revision": 1}).status_code == 500


def test_driver_candidates_opt_in_to_saved_ronghui_details(setup):
    client, finance, state = setup
    calls = []

    def candidates(driver, first, last, draft, *, include_ronghui=False):
        calls.append((driver, str(first), str(last), draft, include_ronghui))
        return {"confirmed": [], "manual_pending": []}

    finance.driver_settlement_candidates = candidates
    url = f"{BASE}/driver-settlements/candidates?driver_id=3&start=2026-11-01&end=2026-11-30"
    assert client.get(url).status_code == 200
    assert client.get(url + "&include_ronghui=1").status_code == 200
    for value in ("", "0", "true", "2", "1&include_ronghui=1"):
        assert client.get(url + "&include_ronghui=" + value).status_code == 400
    assert calls == [(3, "2026-11-01", "2026-11-30", None, enabled) for enabled in (False, True)]
    assert not state["reads"]


def test_assign_rows_to_driver_and_driver_pages(setup):
    """2026-12-01：快照里的行分给司机；分完重建账单带司机名；作废结算单只允许超级管理员。"""
    client, finance, _state = setup
    bill = query(client)
    row = bill["rows"][0]
    stale = client.post(f"{BASE}/assign", json={"request_id": "x", "snapshot_id": bill["snapshot_id"], "driver_id": 3,
                                                 "items": [{"tracking_number": "R001", "fingerprint": "old"}]}).json()["data"]
    assert stale["failed"] == 1 and not hasattr(finance, "assigned")
    done = client.post(f"{BASE}/assign", json={"request_id": "x", "snapshot_id": bill["snapshot_id"], "driver_id": "3",
                                                "items": [{"tracking_number": "R001", "fingerprint": row["fingerprint"]}]})
    assert done.status_code == 200, done.text
    data = done.json()["data"]
    assert finance.assigned == [("R001", 3)] and data["bill"]["rows"][0]["driver_name"] == "张师傅"
    bad = client.post(f"{BASE}/assign", json={"request_id": "x", "snapshot_id": bill["snapshot_id"], "driver_id": "x",
                                               "items": [{"tracking_number": "R001", "fingerprint": "f"}]})
    assert bad.status_code == 400
    outside = client.post(f"{BASE}/assign", json={"request_id": "x", "snapshot_id": bill["snapshot_id"], "driver_id": 3,
                                                   "items": [{"tracking_number": "R003", "fingerprint": "f"}]})
    assert outside.status_code == 409  # 融辉未结算的单不在账单里，不能分
    assert client.get(f"{BASE}/rules").json()["data"]["drivers"] == [{"id": 3, "name": "张师傅", "status": "active"}]
    bad_id = client.get(f"{BASE}/driver-settlements/candidates?driver_id=0")
    assert bad_id.status_code == 400, bad_id.text
    assert client.post(f"{BASE}/driver-settlements/1/void", json={"expected_revision": 1}).status_code == 500


def test_extra_fee_saves_snapshot_row_and_rebuilds_payable(setup):
    """2026-12-03：其他增值费只认本次快照里的行与指纹，保存后重建账单，应付含其他增值费。"""
    client, finance, _state = setup
    bill = query(client)
    row = bill["rows"][0]
    stale = client.post(f"{BASE}/extra-fee", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                                                    "tracking_number": "R001", "fingerprint": "old", "amount": "5",
                                                    "reason": "上楼"})
    assert stale.status_code == 409 and not hasattr(finance, "extra")
    done = client.post(f"{BASE}/extra-fee", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                                                   "tracking_number": "r001", "fingerprint": row["fingerprint"],
                                                   "amount": "5", "reason": "上楼"})
    assert done.status_code == 200, done.text
    rebuilt = done.json()["data"]["bill"]["rows"][0]
    assert finance.extra == ("R001", {"amount": "5", "reason": "上楼"})
    assert rebuilt["extra_fee"] == "5.0000" and rebuilt["extra_fee_reason"] == "上楼"
    assert Decimal(rebuilt["payable_total"]) == Decimal(row["payable_total"]) + 5
    extra_field = client.post(f"{BASE}/extra-fee", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                                                          "tracking_number": "R001", "fingerprint": "f", "driver_id": 1})
    assert extra_field.status_code == 400


@pytest.mark.parametrize("historical", [False, True])
def test_refresh_reconfirms_changed_confirmed_rows_only(setup, monkeypatch, historical):
    """2026-12-03 用户：先保存（已确认）后又补申请了增值费，点刷新要补上；定为全部按最新重算。
    已确认没结算、金额变了的重新确认；已进结算单的、不在账单的只说明原因。"""
    import agent.delivery_bills_api as api
    monkeypatch.setattr(api, "_today", lambda: __import__("datetime").date(2026, 12, 28))
    client, finance, _state = setup
    if historical:
        _state.update(no_arrival=["R001"], methods={"R001": {"delivery_method": "派送"}})
    # R001 确认时融辉还没有上楼费：增值费 0、应付只有派送费 17.75；R002 已进结算单 #9。
    finance.items["R001"] = {"status": "confirmed", "delivery_fee": "17.75", "delivery_rule_id": 5, "delivery_steps": [],
                             "payable_total": "17.75", "ronghui_amount": "43.5", "value_added_total": "0",
                             "extra_fee": "2", "revision": 3, "driver_id": 3}
    finance.items["R002"] = {"status": "confirmed", "delivery_fee": "10", "delivery_rule_id": 5, "delivery_steps": [],
                             "payable_total": "10", "ronghui_amount": "18", "value_added_total": "0",
                             "revision": 1, "settlement_id": 9}
    written = []

    def refresh_delivery_bills(rows, *, request_id, actor):
        written.extend(rows)
        return {row["tracking_number"]: {"ok": True} for row in rows}

    finance.refresh_delivery_bills = refresh_delivery_bills
    response = client.post(f"{BASE}/refresh", json={"request_id": "4f1c8b3e-1d2a-4c55-9e0b-6a7d8c9e0f12",
                                                     "codes": ["R001", "R002", "R404"]})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    outcome = {item["tracking_number"]: item for item in data["results"]}
    assert _state["reads"] == [["R001", "R002", "R404"]]
    assert outcome["R001"]["outcome"] == "refreshed"
    # 重算：上楼费 12 进增值费，其他增值费 2 照旧，应付 17.75 + 12 + 2。
    assert outcome["R001"]["before"]["payable_total"] == "17.7500"
    assert outcome["R001"]["after"] == {"delivery_fee": "17.7500", "value_added_total": "12.0000",
                                        "payable_total": "31.7500"}
    assert outcome["R002"]["outcome"] == "skipped" and "#9" in outcome["R002"]["message"]
    assert outcome["R404"]["outcome"] == "skipped" and "没有结算记录" in outcome["R404"]["message"]
    assert [row["tracking_number"] for row in written] == ["R001"] and written[0]["item_revision"] == 3
    assert written[0]["date_source"] == ("settlement" if historical else "arrival")
    assert written[0]["arrival_date"] == ("2026-11-05" if historical else "2026-11-02")
    assert (data["refreshed"], data["skipped"], data["failed"]) == (1, 2, 0)
    assert data["bill"]["by_codes"]

    # 金额和确认时一样：不写。
    finance.items["R001"].update(payable_total="31.75", value_added_total="12", ronghui_amount="55.5",
                                 ronghui_types=written[0]["ronghui_types"])
    written.clear()
    again = client.post(f"{BASE}/refresh", json={"request_id": "4f1c8b3e-1d2a-4c55-9e0b-6a7d8c9e0f13",
                                                  "codes": ["R001"]}).json()["data"]
    assert again["results"][0]["outcome"] == "unchanged" and written == []

    # 网点的派送费和回单服务费互抵，实结总额与司机应付都未变化。
    _state["rows"] = settlement_rows()
    _state["rows"][0]["BALANCE_CUR_MONEY"] = "42.5"
    _state["rows"][1]["BALANCE_CUR_MONEY"] = "1"
    changed = client.post(f"{BASE}/refresh", json={"request_id": "4f1c8b3e-1d2a-4c55-9e0b-6a7d8c9e0f14",
                                                    "codes": ["R001"]}).json()["data"]
    assert changed["refreshed"] == 1 and len(written) == 1
    assert written[0]["ronghui_delivery_fee"] == "42.5000" and written[0]["ronghui_amount"] == "55.5000"
    assert written[0]["payable_total"] == "31.7500"
    bad = client.post(f"{BASE}/refresh", json={"request_id": "x", "codes": []})
    assert bad.status_code == 400


def test_rules_view_lists_handbook_fees_and_types_for_value_added(setup):
    """派送费规则弹窗勾选增值费（2026-12-04）：给出业务手册已生效的费用和见过的融辉结算类型；改勾选只给超级管理员。"""
    client, finance, _state = setup
    query(client)  # 2026-12-06 起完整类型另由 /ronghui-types 从原站读，这里只列设置和规则里用到的
    data = client.get(f"{BASE}/rules").json()["data"]
    assert data["handbook_fees"] == [] and data["handbook_fees_error"] == ""
    assert "付上楼费收入" in data["ronghui_types"] and "付卸货费" in data["ronghui_types"]
    assert not any(kind.startswith("付派送费") for kind in data["ronghui_types"])
    assert data["settings_value_added_types"] == ["付上楼费收入", "付卸货费"]
    assert client.post(f"{BASE}/rules/5/value-added",
                       json={"request_id": "x", "expected_revision": 1, "value_added": []}).status_code == 500


def test_rules_view_reads_handbook_fees_and_survives_failure():
    finance = FakeFinance()
    calls = {"fail": False}

    def fees():
        if calls["fail"]:
            raise RuntimeError("database down")
        return [{"fee_kind": "k2", "fee_name": "卸货费"}, {"fee_kind": "k1", "fee_name": "上楼费"},
                {"fee_kind": "k1", "fee_name": "上楼费"}, {"fee_kind": "", "fee_name": "无"}]

    app = FastAPI()
    app.include_router(create_delivery_bills_router(
        finance_provider=lambda: finance, arrivals_reader=lambda *args: {}, settlement_reader=None,
        admin_provider=lambda request: SimpleNamespace(actor_id="7", display_name="会计", roles=("admin",)),
        super_admin_provider=lambda request: SimpleNamespace(actor_id="1", display_name="超管", roles=("super_admin",)),
        handbook_fees_provider=fees))
    client = TestClient(app, raise_server_exceptions=False)
    data = client.get(f"{BASE}/rules").json()["data"]
    assert data["handbook_fees"] == [{"fee_kind": "k1", "fee_name": "上楼费"}, {"fee_kind": "k2", "fee_name": "卸货费"}]
    calls["fail"] = True
    data = client.get(f"{BASE}/rules").json()["data"]
    assert data["handbook_fees"] == [] and "暂时读不到" in data["handbook_fees_error"] and data["rules"]


def test_ronghui_types_come_live_from_platform_with_recent_first():
    """2026-12-06：规则弹窗的结算类型下拉＝原站完整列表，只要“付”开头、不以“付派送费”开头；近三个月结过钱的排前面。"""
    finance = FakeFinance()
    state = {"fail": False, "actors": []}

    async def types_reader(actor):
        state["actors"].append(actor.actor_id)
        if state["fail"]:
            raise FinanceError("DELIVERY_TYPES_UNAVAILABLE", "融辉结算类型读取失败：账号登录已失效", http_status=502)
        return {"types": ["付木架服务费", "付其他费用", "付清点费收入", "付派送费", "付派送费折让", "收派送费", "付上楼费收入"],
                "recent": {"付清点费收入": "195.1", "付其他费用": "10", "付派送费": "92660.08", "收派送费": "-530"},
                "recent_start": "2026-09-05", "recent_end": "2026-12-06", "fetched_at": "2026-12-06 10:00:00"}

    app = FastAPI()
    app.include_router(create_delivery_bills_router(
        finance_provider=lambda: finance, arrivals_reader=lambda *args: {}, settlement_reader=None,
        admin_provider=lambda request: SimpleNamespace(actor_id="7", display_name="会计", roles=("admin",)),
        super_admin_provider=lambda request: SimpleNamespace(actor_id="1", display_name="超管", roles=("super_admin",)),
        balance_types_reader=types_reader))
    client = TestClient(app, raise_server_exceptions=False)
    data = client.get(f"{BASE}/ronghui-types").json()["data"]
    assert data["options"] == [
        {"type": "付清点费收入", "recent_amount": "195.1"}, {"type": "付其他费用", "recent_amount": "10"},
        {"type": "付木架服务费", "recent_amount": None}, {"type": "付上楼费收入", "recent_amount": None}]
    assert (data["recent_start"], data["recent_end"]) == ("2026-09-05", "2026-12-06") and state["actors"] == ["7"]
    state["fail"] = True
    response = client.get(f"{BASE}/ronghui-types")
    assert response.status_code == 502 and "登录已失效" in response.text


def test_scan_and_widely_spaced_upload_include_late_income(setup):
    client, _, state = setup
    for codes in (["R001"], ["R010", "R001"]):
        reply = client.post(f"{BASE}/query", json={"codes": codes})
        assert reply.status_code == 200, reply.text
        bill = reply.json()["data"]
        assert state["reads"][-1] == codes and "settlement_window" not in bill
        assert bill["rows"][0]["value_added_total"] == "12.0000"
        assert bill["rows"][0]["payable_total"] == "29.7500"
        assert bill["summary"]["unsettled_count"] == len(codes) - 1


@pytest.mark.parametrize("missing", [[], ["R001"]])
def test_settlement_reader_forwards_codes_only(missing):
    import asyncio
    from agent.delivery_bills_api import settlement_reader_for
    from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

    async def invoke(operation, params, **kwargs):
        assert operation == "delivery-bill-settlements"
        expected = {"account_id": SETTLEMENT_ACCOUNT_ID, "codes": ["R001"]}
        if missing:
            expected["method_check_codes"] = missing
        assert params == expected
        return {"ok": True, "data": {"rows": []}}

    reader = settlement_reader_for(SimpleNamespace(invoke=invoke))
    result = asyncio.run(reader(["R001"], SimpleNamespace(actor_id="7", roles=("admin",)),
                                method_check_codes=missing))
    assert result == {"rows": []}


def test_no_arrivals_skips_platform_without_reading_other_dates(setup):
    client, _, state = setup
    state["empty_arrivals"] = True
    bill = query(client)
    assert not state["reads"] and not bill["settlement_read"]
    assert bill["summary"]["arrival_count"] == 0
    assert bill["missing_dates"] == ["2026-11-01"]


def test_repricing_requires_super_admin_and_passes_no_amounts(setup):
    limited, _, _ = setup
    for action in ("rules/reprice", "rules/reprice/preview"):
        assert limited.post(f"{BASE}/{action}", json={"driver_id": 3}).status_code == 500
    finance = FakeFinance()
    finance.preview_delivery_reprice = lambda data: {"preview_hash": "preview", "scope": data}
    finance.reprice_delivery_fees = lambda data, request_id, actor: {
        "scope": data, "request_id": request_id, "operator": actor.actor_id}
    app = FastAPI()
    app.include_router(create_delivery_bills_router(
        finance_provider=lambda: finance, arrivals_reader=None, settlement_reader=None,
        admin_provider=lambda request: None,
        super_admin_provider=lambda request: SimpleNamespace(actor_id="1", display_name="超管", roles=("super_admin",))))
    client = TestClient(app)
    preview = client.post(f"{BASE}/rules/reprice/preview", json={"driver_id": 3, "request_id": "p"}).json()["data"]
    assert preview["scope"] == {"driver_id": 3}
    data = {"confirmed": True, "driver_id": 3, "preview_hash": preview["preview_hash"]}
    result = client.post(f"{BASE}/rules/reprice", json={"request_id": "q", **data}).json()["data"]
    assert result == {"scope": data, "operator": "1", "request_id": "q"}


def test_manual_preview_reads_platform_without_fetching_rules(setup):
    client, finance, state = setup
    state["no_arrival"] = ["R001"]
    finance.delivery_rules = lambda: pytest.fail("人工填费不得加载计费规则")
    data = client.post(f"{BASE}/query", json={"codes": ["R001", "R002", "NO1"], "preview_driver_id": 3,
                                              "manual_pricing": True}).json()["data"]
    assert state["checks"] == []
    row, arrival, missing = data["manual_rows"]
    assert row["date_source"] == "settlement" and row["arrival_date"] == "2026-11-05"
    assert row["ronghui_amount"] == "55.5000" and row["ronghui_delivery_fee"] == "40.5000"
    assert arrival["date_source"] == "arrival" and arrival["arrival_date"] == "2026-11-04"
    assert missing["arrival_date"] is None and missing["ronghui_amount"] is None
    assert all(r["delivery_fee"] is r["value_added_total"] is r["payable_total"] is None for r in data["manual_rows"])
    finance.add_manual_batch = lambda body, rows, request_id, actor: {"platform": rows[0]["ronghui_amount"]}
    body = {"driver_id": 3, "items": [{"tracking_number": "R001", "changes": {}}], "confirmed": True,
            "snapshot_id": data["snapshot_id"]}
    assert client.post(f"{BASE}/driver-manual", json=body).json()["data"] == {"platform": "55.5000"}
    assert client.post(f"{BASE}/driver-manual", json={**body, "driver_id": 4}).status_code == 400


def test_pending_manual_line_never_becomes_automatic_when_platform_pays(setup):
    client, finance, _ = setup
    finance.items["R001"] = {"status": "open", "entry_source": "manual", "driver_id": 3, "revision": 4,
                             "delivery_fee": "31.00", "value_added_total": None, "payable_total": None}
    bill = client.post(f"{BASE}/query", json={"codes": ["R001"], "preview_driver_id": 3}).json()["data"]
    line = bill["rows"][0]
    assert not line["can_confirm"] and line["delivery_rule_id"] is None
    assert line["delivery_fee"] == "31.0000" and line["value_added_total"] is None and line["payable_total"] is None
    assert bill["summary"]["payable_total"] == bill["summary"]["delivery_total"] == "0.0000"
    result = client.post(f"{BASE}/confirm", json={"request_id": "x", "snapshot_id": bill["snapshot_id"],
                         "items": [{"tracking_number": "R001", "fingerprint": line["fingerprint"]}]})
    assert result.json()["data"]["failed"] == 1 and not finance.confirmed_rows


def test_income_sync_only_persists_queried_platform_rows(setup, monkeypatch):
    from shared.finance import delivery_income
    client, finance, state = setup
    saved = []

    def record(repo, codes, rows, *, actor, request_id, failed=False):
        assert repo is finance and actor.actor_id == "7"
        saved.append((codes, rows, request_id, failed))
        return {"checked": len(codes), "issues": [], "added": len(rows)}

    monkeypatch.setattr(delivery_income, "save_income", record)
    invalid = client.post(f"{BASE}/income-sync", json={"codes": ["R001"], "amount": 999, "request_id": "fake"})
    assert invalid.status_code == 400 and not saved
    ok = client.post(f"{BASE}/income-sync", json={"codes": ["R001"], "request_id": "check1"})
    assert ok.json()["data"]["added"] == 3
    assert saved == [(["R001"], settlement_rows()[:3], "check1", False)]
    state["settlement_error"] = "平台暂时不可用"
    error = client.post(f"{BASE}/income-sync", json={"codes": ["R001"], "request_id": "check2"})
    assert error.status_code == 502 and saved[-1] == (["R001"], [], "check2", True)
