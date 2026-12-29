"""Synthetic examples shaped like the V5 开单列表, with no customer or login data."""

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from jsonschema import Draft202012Validator

from agent.boyi_mcp import native_orders, order_watch
from agent.send_waybills_business import WaybillQuerySource
from agent.shipping_register import build_shipping_register
from agent.tms_runtime.account_manager import AutomationAccountManager
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.scripts import best_send_waybills as origin
from plugin_core_adapters.waybill_query import _best_shipping_source, prepare_shipping_sources
from shared.waybill_source_coverage import WaybillSourceScope

DAY = date(2026, 12, 10)
SCOPE = WaybillSourceScope("best", "best:trans-order", "site:23", "test")
MASTER = "82000000000"


def parcel(i, master=MASTER):
    return {
        "transOrderCode": master,
        "subCode": master + f"{i:03}",
        "subOrderStatus": "HUB_ARRIVED",
        "transOrderId": int(master),
        "siteId": 23,
        "id": i,
        "recordCreatedTime": "2026-12-10 16:10:22",
    }


class Source:
    def __init__(self, count=12, fault=None):
        self.rows = [parcel(i + 1) for i in range(count)]
        self.fault = fault
        self.calls = []

    def request_original_page(self, method, url, **kwargs):
        assert not kwargs["allow_redirects"] and 0 < kwargs["timeout"] <= 20
        if url == origin.SITE_URL:
            assert method == "GET" and kwargs["params"] == {"jsonpCallback": "shippingContext"}
            return kwargs["response_consumer"](
                SimpleNamespace(status_code=200, text='shippingContext({"siteVo":{"id":23}});')
            )
        assert method == "POST" and url == origin.LIST_URL
        body = kwargs["json"]
        page = body["currentPage"]
        self.calls.append(page)
        assert body == {
            "currentPage": page,
            "pageSize": 20,
            "recordTimeStart": "2026-12-10 00:00:00",
            "recordTimeEnd": "2026-12-10 23:59:59",
            "siteId": "23",
        }
        response = {"currentPage": 0, "pageSize": 0, "count": 0}
        if self.rows:
            response.update(
                currentPage=page, pageSize=20, count=len(self.rows), list=self.rows[(page - 1) * 20 : page * 20]
            )
        if self.fault:
            self.fault(response, self.calls)
        return kwargs["response_consumer"](
            SimpleNamespace(status_code=200, json=lambda: {"code": "200", "pageList": response})
        )


class Lifecycle:
    async def call_read(self, *, operation, account_ids, handler):
        assert tuple(account_ids) == ("test",)
        return await handler()


def test_finance_uses_current_notes_only_for_authorised_shipping_accounts(monkeypatch):
    def row(system, key, name, *, default=False, active=True):
        return dict(system=system, account_id=key, name=name, is_default=default, is_active=active)

    rows = [
        row("best", "best_default", "原寄件部", default=True),
        row("best", "best_other", "其他账号"),
        row("yunda", "yunda_default", "测试分拨部", default=True),
        row("yunda", "inactive", "已停用", default=True, active=False),
        row("ronghui", "ronghui_daxiang_s", "同名网点"),
        row("ronghui", "price_default", "同名网点"),
        row("ronghui", "unbound", "未绑定", default=True),
    ]
    manager = AutomationAccountManager.__new__(AutomationAccountManager)
    manager._load_accounts = lambda: rows
    manager._save_accounts = Mock()
    manager.list_accounts = Mock(wraps=manager.list_accounts)
    monkeypatch.setattr("agent.tms_runtime.account_manager.get_account_manager", lambda: manager)
    catalog = MagicMock()
    catalog.list.return_value = [
        SimpleNamespace(plugin_id="sync_daily_send_orders_v2", account_bindings={"daily_send_source": key})
        for key in ("ronghui_daxiang_s", "price_default")
    ]
    reader = build_shipping_register(lambda s, a: prepare_shipping_sources(s, a, catalog=catalog), Lifecycle())

    def options(source, expected):
        manager.list_accounts.reset_mock()
        assert asyncio.run(reader({"source": source}, 90)) == {
            "source": source, "accounts": list(expected), "account_names": expected,
        }
        manager.list_accounts.assert_called_once_with(include_status=False)

    options("yunda", {"yunda_default": "测试分拨部"})
    options("ronghui", {"price_default": "同名网点", "ronghui_daxiang_s": "同名网点"})
    options("best", {"best_default": "原寄件部"})
    manager.update_name("best_default", "新寄件部")
    options("best", {"best_default": "新寄件部"})
    manager.update_name("best_default", "best_default")
    options("best", {"best_default": "best_default"})
    with pytest.raises(DirectBusinessError):
        asyncio.run(reader({"source": "best", "account": "best_other", "day": str(DAY)}, 90))
    catalog.list.return_value[0].account_bindings["daily_send_source"] = "best_default"
    with pytest.raises(DirectBusinessError):
        asyncio.run(reader({"source": "ronghui"}, 90))


def test_master_count_received_in_mcp_and_finance(monkeypatch):
    source = Source()
    descriptor = dict(account_id="test", system="best", session_profile="best_fixture")
    manager = Mock()
    manager.require_active_binding_descriptor.return_value = descriptor
    monkeypatch.setattr("agent.tms_runtime.session_broker.get_session_broker", lambda _: source)
    binding = _best_shipping_source(manager, descriptor)

    def resolve(platform):
        assert platform == "best"
        return binding

    async def invoke():
        args = {"platform": "best", "day": str(DAY)}
        tool = next(t for t in order_watch.TOOLS if t["name"] == order_watch.DAY)
        assert Draft202012Validator(tool["inputSchema"]).is_valid(args)
        assert not Draft202012Validator(order_watch.TOOLS[-1]["inputSchema"]).is_valid(args)
        station = SimpleNamespace(day_sources=lambda _: (("test",), resolve), invocations=Lifecycle(), plugins=None)
        monkeypatch.setattr(order_watch.desk, "decisions", AsyncMock(return_value=["verify_funds"]))
        monkeypatch.setattr(order_watch.desk, "access_for", AsyncMock())
        monkeypatch.setattr(native_orders, "today", lambda: date(2026, 12, 28))
        data = await order_watch._shipping_day(order_watch.DAY, args, station, None)
        assert data["total"] == 1 and data["items"][0]["parcel_count"] == 12
        assert data["items"][0]["funds"] == "unknown" and data["items"][0]["waybill_no"] == MASTER
        reader = build_shipping_register(lambda s, a: (("test",), resolve, {"test": "测试网点"}), Lifecycle())
        assert await reader({"source": "best"}, 90) == {
            "source": "best", "accounts": ["test"], "account_names": {"test": "测试网点"}
        }
        batch = await reader({"source": "best", "day": str(DAY), "account": "test"}, 90)
        assert batch["count"] == 1 and len(batch["rows"][0]["parcels"]) == 12
        assert "revenue" not in batch["rows"][0]
        with pytest.raises(DirectBusinessError):
            await reader({"source": "best", "day": str(DAY), "account": "other"}, 90)

    asyncio.run(invoke())


def test_empty_and_parcels_split_across_pages():
    assert origin.collect_day(Source(0), DAY, "23") == ([], 0)
    source = Source(23)
    source.rows[-1] = parcel(23, "82000000001")
    rows, count = origin.collect_day(source, DAY, "23")
    assert source.calls == [1, 2, 1] and count == 2 and [len(r["parcels"]) for r in rows] == [22, 1]


@pytest.mark.parametrize(
    "fault",
    [
        lambda p, c: p.update(count=22) if c == [1, 2] else None,
        lambda p, c: p["list"].pop() if len(c) == 2 else None,
        lambda p, c: p["list"].__setitem__(0, parcel(1)) if len(c) == 2 else None,
        lambda p, c: p["list"].__setitem__(0, parcel(77)) if len(c) == 3 else None,
        lambda p, c: p["list"][0].update(recordCreatedTime="2026-12-11 01:00:00"),
        lambda p, c: p["list"][0].update(siteId=99),
        lambda p, c: p["list"][0].update(subOrderStatus=None),
        lambda p, c: p["list"][0].update(transOrderCode="82000000001"),
        lambda p, c: p.update(count=False),
        lambda p, c: p.pop("list"),
    ],
)
def test_bad_pages_do_not_become_empty(fault):
    with pytest.raises(ValueError):
        origin.collect_day(Source(23, fault), DAY, "23")


def test_scoped_ledger_source_over_100_and_bad_totals():
    async def check():
        for count in (101, 100):
            scope = WaybillSourceScope("ronghui", "abc", "site", "test")
            records = [
                dict(open_date=str(DAY), source_record_id=str(i), waybill_no=str(i), revenue=99, freight_fee=88)
                for i in range(101)
            ]
            binding = WaybillQuerySource(scope, lambda day: (records, count))
            reader = build_shipping_register(lambda s, a: (("test",), lambda p: binding, {}), Lifecycle())
            query = {"source": "ronghui", "account": "test", "day": str(DAY)}
            if count == 101:
                rows = (await reader(query, 90))["rows"]
                assert len(rows) == 101 and rows[-1] == {"waybill_no": "100"}
            else:
                with pytest.raises(DirectBusinessError):
                    await reader(query, 90)

    asyncio.run(check())
