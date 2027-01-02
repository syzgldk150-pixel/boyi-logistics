"""Real ZIP, CPython 3.10 sandbox and Unix Broker with synthetic platforms.

Only the external platform transport is replaced. Manifest permissions, exact
account-role resolution, capability projection, SDK protocol, execution sandbox
and Host observation/result verification run through the production code.
"""

from copy import deepcopy
from decimal import Decimal
import json
import zipfile

import pytest

from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginExecutionError
from tests.service_v2_production_protocol_support import PackagedConnectorHost
from tests.service_v2_package_fixture import build_production_plugin_fixture
from tests.test_account_context import add_cookie, setup_account
from tests.test_quote_best_v2 import FakeClient as BestFixture
from tests.test_quote_ronghui_v2 import FakeClient as RonghuiFixture, configure_direct
from tests.test_quote_yunda_v2 import SITE, Client as YundaFixture


INPUT = {"address": "测试省测试市测试区虚构路1号", "weight": 1000, "volume": 1}
ACCOUNTS = {"ronghui": "chosen", "yunda": "chosen-yunda", "best": "chosen-best"}


class BoundAccounts:
    def __init__(self, *, wrong_yunda=False):
        self.calls = []
        self.systems = {value: key for key, value in ACCOUNTS.items()}
        if wrong_yunda:
            self.systems[ACCOUNTS["yunda"]] = "ronghui"

    def require_active_binding_descriptor(self, *, account_id, allowed_systems):
        self.calls.append((account_id, tuple(allowed_systems)))
        system = self.systems[account_id]
        if tuple(allowed_systems) != (system,):
            raise PluginExecutionError("synthetic wrong bound system", code="BROKER_ACCOUNT_SYSTEM_MISMATCH")
        return {"account_id": account_id, "system": system, "account_purpose": "test"}


def packaged_host(tmp_path, monkeypatch, *, unavailable=(), wrong_yunda=False):
    monkeypatch.setattr("tests.service_v2_production_protocol_support.build_plugin_zip", build_production_plugin_fixture)
    fixtures = {"ronghui": RonghuiFixture(), "yunda": YundaFixture(), "best": BestFixture()}
    # Use the existing real account.context handler and only synthetic saved state.
    session, closed, _ = setup_account(monkeypatch)
    add_cookie(session, fixtures["ronghui"].context())
    calls = []

    class Transport:
        def __init__(self, *, system, account_id):
            assert account_id == ACCOUNTS[system]
            self.system = system

        def exchange(self, declaration, body, *, mark_write_started):
            assert declaration["account_role"] == self.system + "_quote"
            assert declaration["action"] in {"read_json", "read_text"}
            calls.append((self.system, declaration["name"], deepcopy(body)))
            if self.system in unavailable:
                raise PluginExecutionError("synthetic platform unavailable", code="BLOCKED_LOGIN")
            client = fixtures[self.system]
            if self.system == "ronghui":
                response = client.request(declaration["name"], body)
            else:
                response = client.request(declaration["name"], body, text=declaration["action"] == "read_text")
            return {"status_code": 200, "response": response}

        def close(self):
            pass

    monkeypatch.setattr("agent.automation_plugins.account_http.AccountHTTPTransport", Transport)
    context = CoreBrokerInvocationContext(
        automation_id="isolated-three-platform-quote", plugin_version="1.0.8",
        tool_name="quote_prices_v2", operation="http.request", action="read_json", role="ronghui_quote",
        account_bindings={system + "_quote": (account,) for system, account in ACCOUNTS.items()},
    )
    resolver = BoundAccounts(wrong_yunda=wrong_yunda)
    host = PackagedConnectorHost(tmp_path, "quote_prices_v2", ConnectorRegistry(), context, account_resolver=resolver)
    with zipfile.ZipFile(tmp_path / "plugin.zip") as archive:
        assert not any("__pycache__" in name or name.endswith(".pyc") for name in archive.namelist())
    return host, fixtures, calls, resolver, closed


def _assert_yunda_price_modes(yunda, calls):
    # For each delivery method the fixed price is the quote. The second calculation is informational only.
    assert [row["label"] for row in yunda["quotes"]] == ["韵达自提（一口价）", "韵达派送（一口价）"]
    assert yunda["details"][:2] == ["韵达自提（非一口价）：12.39元", "韵达派送（非一口价）：12.39元"]
    for endpoint in ("yunda_weight", "yunda_price"):
        assert [body["CheckFixedCost"] for _, name, body in calls if name == endpoint] == ["1", "0", "1", "0"]


@pytest.mark.parametrize("entrypoint", ["console", "feishu"])
@pytest.mark.parametrize("omit_volume", [False, True])
def test_real_zip_three_platforms_use_exact_roles_and_observed_reads(tmp_path, monkeypatch, entrypoint, omit_volume):
    host, _, calls, resolver, closed = packaged_host(tmp_path, monkeypatch)
    arguments = {key: value for key, value in INPUT.items() if not omit_volume or key != "volume"}
    result = host.execute(arguments, operation="quote", entrypoint=entrypoint)
    assert result["status"] == "SUCCESS", result
    assert host.verified_outcome.accepted
    # This is the Host HTTP permission. The actual subprocess is still launched
    # by BubblewrapPluginSandbox in its separate, unshared network namespace.
    assert host.contract.runtime_permissions["network"] is True
    for system in ACCOUNTS:
        assert result["data"][system]["status"] == "success", result
        assert result["data"][system]["quotes"]
        assert result["data"][system]["details"]
        assert any("网点" in line for line in result["data"][system]["details"])
        assert (ACCOUNTS[system], (system,)) in resolver.calls
    assert set(system for system, _, _ in calls) == set(ACCOUNTS)
    assert result["meta"]["record_count"] == sum(len(result["data"][key]["quotes"]) for key in ACCOUNTS)
    assert result["meta"]["write_outcome"] == "NOT_APPLIED"
    assert result["data"]["request"]["volume"] == ("0.1" if omit_volume else "1")
    assert result["data"]["request"].get("volume_defaulted", False) is omit_volume
    _assert_yunda_price_modes(result["data"]["yunda"], calls)
    expected_volume = Decimal(result["data"]["request"]["volume"])
    for system, name, body in calls:
        if name == "ronghui_quote":
            request = json.loads(body["data"])[0]
            assert Decimal(str(request["VOLUME"])) == expected_volume
        elif name == "yunda_weight":
            assert Decimal(str(body["vol"])) == expected_volume
            assert body["CheckHeavyWeight"] == "1"
            assert body["CheckBulkCargo"] == "0"
        elif name == "yunda_price":
            assert body["CheckHeavyWeight"] == "1"
            assert body["CheckBulkCargo"] == "0"
            assert body["SettlementTotalNumber"] == "1000.00"
        elif name in {"best_weight", "best_quote"}:
            assert Decimal(str(body["cubic"])) == expected_volume
    assert [line for line in result["data"]["yunda"]["details"] if "报价选项" in line] == [
        "韵达自提报价选项：韵重货＋一口价", "韵达派送报价选项：韵重货＋一口价",
    ]
    assert host.receipts == [] and closed == [True]
    assert all(row["write_started"] is False for row in host.observations)
    assert set(result["meta"]["evidence_refs"]) == {row["evidence_ref"] for row in host.observations}
    assert {row["role"] for row in host.observations} == {key + "_quote" for key in ACCOUNTS}


@pytest.mark.parametrize("entrypoint", ["console", "feishu"])
def test_real_zip_large_volume_uses_fixed_cost_and_fresh_chargeable_weight(tmp_path, monkeypatch, entrypoint):
    host, fixtures, calls, _, _ = packaged_host(tmp_path, monkeypatch)
    fixtures["yunda"].replacements["yunda_weight"] = {
        "info": 1, "data": 2000, "Tfr": 2000, "Del": 2000, "CheckBulkCargo": 0,
    }
    result = host.execute({**INPUT, "volume": 10}, operation="quote", entrypoint=entrypoint)
    assert result["status"] == "SUCCESS", result
    assert host.verified_outcome.accepted
    yunda = result["data"]["yunda"]
    assert yunda["status"] == "success" and len(yunda["quotes"]) == 2
    _assert_yunda_price_modes(yunda, calls)
    assert yunda["warnings"] == []
    assert [line for line in yunda["details"] if "报价选项" in line] == [
        "韵达自提报价选项：仅一口价（韵重货不适用）",
        "韵达派送报价选项：仅一口价（韵重货不适用）",
    ]
    for endpoint in ("yunda_weight", "yunda_price"):
        bodies = [body for _, name, body in calls if name == endpoint]
        for body in bodies:
            assert body["CheckHeavyWeight"] == body["CheckBulkCargo"] == "0"
            if endpoint == "yunda_weight":
                assert body["vol"] == "10"
            else:
                assert body["Volume"] == "10"
                assert body["SettlementTotalNumber"] == "2000.00"
    assert host.receipts == []
    assert all(row["write_started"] is False for row in host.observations)


@pytest.mark.parametrize("entrypoint,level", [("console", "分拨"), ("feishu", "操作场")])
@pytest.mark.parametrize("covered", [True, False])
def test_real_zip_ronghui_direct_dispatch_keeps_provider_isolation(tmp_path, monkeypatch, entrypoint, level, covered):
    host, fixtures, calls, _, _ = packaged_host(tmp_path, monkeypatch)
    configure_direct(fixtures["ronghui"], level=level, covered=covered)
    result = host.execute({"address": INPUT["address"], "weight": 1000}, operation="quote", entrypoint=entrypoint)
    assert result["status"] == "SUCCESS" and host.verified_outcome.accepted
    assert all(result["data"][k]["status"] == "success" for k in ("yunda", "best"))
    assert result["data"]["request"]["volume"] == "0.1"
    rh = result["data"]["ronghui"]
    reads = [name for system, name, _ in calls if system == "ronghui"]
    assert ("ronghui_hall" if level == "分拨" else "ronghui_yard_hall") in reads
    if covered:
        assert rh["status"] == "success" and rh["site_name"] == "测试服务大厅"
        assert len(rh["quotes"]) == 3 and all(item["delivery_method"] == "派送" for item in rh["quotes"])
        assert rh["delivery_notices"]["派送"]["selected"] == "分拨直送"
    else:
        assert rh["status"] == "failed" and "超出" in rh["error"] and not rh["quotes"]
        assert "ronghui_quote" not in reads
    assert not host.receipts and all(not row["write_started"] for row in host.observations)


@pytest.mark.parametrize("volume", [None, 0, -1, "invalid"])
def test_real_zip_explicit_invalid_volume_fails_without_platform_reads(tmp_path, monkeypatch, volume):
    host, _, calls, _, _ = packaged_host(tmp_path, monkeypatch)
    result = host.execute({**INPUT, "volume": volume}, operation="quote", entrypoint="feishu")
    assert result["status"] == "FAILED", result
    assert result["error"]["code"] == "INVALID_REQUEST"
    assert result["data"] == {}
    assert calls == [] and host.observations == () and host.receipts == []


def test_real_zip_one_platform_login_failure_keeps_other_quotes(tmp_path, monkeypatch):
    host, _, calls, _, _ = packaged_host(tmp_path, monkeypatch, unavailable={"best"})
    result = host.execute(INPUT, operation="quote", entrypoint="feishu")
    assert result["status"] == "SUCCESS", result
    assert result["data"]["best"]["status"] == "failed"
    assert result["data"]["best"]["quotes"] == []
    assert "登录" in result["data"]["best"]["error"]
    assert all(result["data"][key]["status"] == "success" for key in ("ronghui", "yunda"))
    assert sum(system == "best" for system, _, _ in calls) == 1
    assert host.receipts == []


def test_real_zip_wrong_account_system_is_blocked_before_http(tmp_path, monkeypatch):
    host, _, calls, _, _ = packaged_host(tmp_path, monkeypatch, wrong_yunda=True)
    result = host.execute(INPUT, operation="quote")
    assert result["status"] == "SUCCESS", result
    assert result["data"]["yunda"]["status"] == "failed"
    assert all(system != "yunda" for system, _, _ in calls)
    assert all(result["data"][key]["status"] == "success" for key in ("ronghui", "best"))


def test_real_zip_all_platform_failures_keep_diagnostics_without_amounts(tmp_path, monkeypatch):
    host, _, calls, _, _ = packaged_host(tmp_path, monkeypatch, unavailable=set(ACCOUNTS))
    result = host.execute(INPUT, operation="quote")
    assert result["status"] == "FAILED", result
    assert result["error"]["code"] == "QUOTE_UNAVAILABLE"
    assert result["meta"]["record_count"] == 0
    assert all(result["data"][key]["quotes"] == [] for key in ACCOUNTS)
    assert len(calls) == 3 and not host.receipts


def test_real_zip_missing_cost_is_not_zero_or_prior_success(tmp_path, monkeypatch):
    host, fixtures, _, _, _ = packaged_host(tmp_path, monkeypatch)
    fixtures["ronghui"].responses["ronghui_quote"] = {"success": True, "result": {"data": [{}]}}
    fixtures["yunda"].replacements["yunda_price"] = {"info": 1, "lb": 2, "data": {}}
    fixtures["best"].responses["best_quote"] = {"code": "200", "voList": []}
    result = host.execute(INPUT, operation="quote")
    assert result["status"] == "FAILED", result
    assert all(result["data"][key]["quotes"] == [] for key in ACCOUNTS)
    assert result["meta"]["record_count"] == 0 and not host.receipts


@pytest.mark.parametrize("delivery, mode", [("自提", "112"), ("派送", "111")])
def test_real_zip_selected_yunda_actual_pieces_only(tmp_path, monkeypatch, delivery, mode):
    host, fixtures, calls, _, _ = packaged_host(tmp_path, monkeypatch)
    fixtures["yunda"].replacements.update({
        "yunda_address": {"info": 1, "data": [{**SITE, "SpecialArea": {}}]},
        "yunda_price": {"info": 1, "lb": 1, "data": {"CostTotal": "99.99", "DotCostTotal": "27.30",
                          "DotSendCost": "0", "DotSubOrderCost": "1.50", "SubOrderCost": "9.50"}},
    })
    data = dict(INPUT, yunda_pieces=100, yunda_delivery=delivery)
    result = host.execute(data, operation="quote", entrypoint="console")
    assert result["status"] == "SUCCESS" and host.verified_outcome.accepted, result
    assert result["meta"]["source_system"] == "yunda" and result["meta"]["record_count"] == 1
    assert set(result["data"]) == {"request", "yunda"}
    checked = result["data"]["yunda"]
    row, = checked["quotes"]
    assert row["pieces"] == 100 and row["amount"] == "27.35" and row["delivery_method"] == delivery
    assert row["chargeable_weight"] == "1000.00" and checked["details"] == ["子单费 ¥1.50", "收派费 ¥0"]
    assert {system for system, _, _ in calls} == {"yunda"}
    body, = [b for _, name, b in calls if name == "yunda_price"]
    assert body["ItemTotalNumber"] == "100" and body["ServiceType"] == mode
    assert body["LogisticsId"] == "0" and body["CheckFixedCost"] == "1"


def test_feishu_mirrored_optional_fields_do_not_enable_single_platform_recheck(tmp_path, monkeypatch):
    host, _, calls, _, _ = packaged_host(tmp_path, monkeypatch)
    result = host.execute(dict(INPUT, yunda_pieces=100, yunda_delivery="派送"), operation="quote", entrypoint="feishu")
    assert result["status"] == "FAILED" and not calls


@pytest.mark.parametrize("overrides", [
    {"yunda_pieces": 100}, {"yunda_delivery": "派送"}, {"yunda_pieces": True, "yunda_delivery": "派送"},
    {"yunda_pieces": 100, "yunda_delivery": "派送", "best_service": "1.123.SEND"},
])
def test_partial_or_mixed_single_carrier_input_rejected_before_any_read(overrides):
    from service_v2_plugins.quote_prices_v2.payload.common import QuoteError, quote_inputs
    with pytest.raises(QuoteError):
        quote_inputs({**INPUT, **overrides})
