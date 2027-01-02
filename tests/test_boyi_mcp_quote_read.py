"""Read one historical, authenticated Console quote. No network or live data."""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from agent.boyi_mcp import ToolProblem, quote_read
from service_v2_plugins.quote_prices_v2.payload.action import run
from shared.automation_project_authorization import AutomationEntrypoint, AutomationProjectInvocation, canonical_sha256
from tests.identity_support import granted

_ACTOR = {"actor_type": "mcp", "authenticated_by": "mcp_client", "actor_id": "17", "roles": ["admin"]}
_ACCESS = replace(granted("business.query", "plugins.execute"), person_id="person-test")
_INPUT = {"weight": 30, "volume": 0.245, "address": "测试区模拟地址不得回显"}
_ID = "49fd2709-2345-4567-bfab-3ce45bf5f346"
_ARGS = {**_INPUT, "platform": "yunda", "invocation_id": _ID}


class _Observed(dict):
    host_evidence_ref = "模拟凭据引用不得回显"


def _quote(client, request):
    prices = {"ronghui_quote": "11.20", "yunda_quote": "0.00", "best_quote": "32.00"}
    client.request("mock", request)
    return {"quotes": [{"label": "韵达派送（一口价）" if client.role == "yunda_quote" else "产品标签不得回显",
                        "delivery_method": "派送",
                        "product_name": "融速达" if client.role == "ronghui_quote" else "产品名不得回显",
                        "amount": prices[client.role], "site_name": "目的站不得回显"}],
            "details": ["原始资料不得回显"], "warnings": ["原始警告不得回显"]}


def _row(inputs=None):
    args = dict(_INPUT if inputs is None else inputs)
    request_id = str(uuid4())
    invocation = AutomationProjectInvocation(
        "quote-instance", 3, AutomationEntrypoint.CONSOLE, "quote", "d" * 64, 1, 2, request_id,
    ).to_dict()
    raw = run(lambda *_, **__: _Observed(response={}), args, providers={
        "ronghui": _quote, "yunda": _quote, "best": _quote,
    })
    assert raw["status"] == "SUCCESS"
    return {
        "source": "console", "status": "COMPLETED", "actor_id": "17",
        "automation_id": "quote-instance", "operation": "automation.quote-instance.run",
        "plugin_id": "quote_prices_v2", "plugin_version": "1.0.12", "generation": 3,
        "invocation_id": _ID, "invocation_json": invocation, "request_id": request_id,
        "arguments_json": args, "result_json": raw,
        "request_sha256": canonical_sha256({"arguments": args, "invocation": invocation, "actor": "17", "preview": None}),
    }


def _read(row, args=None, *, access=_ACCESS, principal=_ACTOR, name=quote_read.NAME, lookup=None):
    async def call(*, operation, handler):
        assert operation == quote_read.NAME
        return await handler()
    repository = SimpleNamespace(get=lookup or Mock(return_value=row))
    # No execution, platform or browser API is provided.
    service = SimpleNamespace(call_read=AsyncMock(side_effect=call), repository=repository)
    result = asyncio.run(quote_read.execute(name, args or _ARGS, access=access, principal=principal, invocations=service))
    repository.get.assert_called_once_with(_ID)
    service.call_read.assert_awaited_once()
    return result


@pytest.mark.parametrize("platform,product,amount", [
    ("yunda", "一口价", "0.00"), ("ronghui", "融速达", "11.20"), ("best", "平台默认产品", "32.00"),
])
def test_one_platform_only_with_exact_observation_time_and_literal_amount(platform, product, amount):
    row = _row()
    answer = _read(row, {**_ARGS, "platform": platform})
    assert answer["platform"] == platform and answer["status"] == "historical_estimate"
    assert answer["observed_at"] == row["result_json"]["meta"]["observed_at"]
    assert answer["volume_m3"] == "0.25" and answer["volume_defaulted"] is False
    assert answer["quotes"] == [{"product": product, "amount": amount, "delivery_method": "派送"}]
    assert answer["price_accepted"] is False and answer["submitted"] is False
    for text in (answer["notice"], quote_read.TOOLS[0]["description"]):
        assert "历史试算，不能作为本次开单价格" in text
    assert "不得回显" not in json.dumps(answer, ensure_ascii=False)
    assert {"address", "actor_id", "invocation_id", "evidence_refs", "details", "site_name"}.isdisjoint(answer)


@pytest.mark.parametrize("version", ["1.0.12", "1.1.0", "1.1.1", "1.1.2"])
def test_reviewed_dispatch_versions_only(version):
    row = _row()
    row["plugin_version"] = version
    row["result_json"]["data"]["ronghui"]["delivery_notices"] = {"派送": {"selected": "分拨直送"}}
    answer = _read(row, {**_ARGS, "platform": "ronghui"})
    assert answer["quotes"] == [{"product": "融速达", "amount": "11.20", "delivery_method": "派送"}]
    assert "delivery_notices" not in answer
    row["plugin_version"] = "9.9.9"
    with pytest.raises(ToolProblem):
        _read(row)


def test_omitted_volume_is_distinguished_from_an_explicit_value():
    params = {key: value for key, value in _INPUT.items() if key != "volume"}
    args = {key: value for key, value in _ARGS.items() if key != "volume"}
    row = _row(params)
    result = _read(row, args)
    assert result["volume_m3"] == "0.1" and result["volume_defaulted"] is True
    with pytest.raises(ToolProblem):
        _read(row, {**args, "volume": 0.1})


@pytest.mark.parametrize("update", [
    {"account_id": "other"}, {"actor_id": "other"}, {"ensure_price": True}, {"price": 0}, {"commit": True},
    {"platform": "fake"}, {"weight": True}, {"weight": float("nan")}, {"volume": float("inf")},
    {"volume": 0}, {"invocation_id": "latest"}, {"address": " \n"},
])
def test_invalid_requests_cannot_access_records(update):
    get = Mock()
    with pytest.raises(ToolProblem):
        _read(None, {**_ARGS, **update}, lookup=get)
    get.assert_not_called()


@pytest.mark.parametrize("override", [
    {"principal": {**_ACTOR, "authenticated_by": "mysql_admin_session"}},
    {"principal": {**_ACTOR, "actor_type": "console"}}, {"principal": {**_ACTOR, "roles": ["super_admin"]}},
    {"access": replace(_ACCESS, person_id=None)}, {"access": replace(_ACCESS, active=False)},
    {"access": replace(_ACCESS, console={})}, {"access": replace(_ACCESS, agent={"business.query": "direct"})},
    {"name": "recalculate_quote"},
])
def test_authority_is_required_in_both_channels(override):
    get = Mock()
    with pytest.raises(ToolProblem):
        _read(None, lookup=get, **override)
    get.assert_not_called()


@pytest.mark.parametrize("update", [
    {"source": "feishu"}, {"actor_id": "99"}, {"plugin_id": "other"}, {"plugin_version": "1.0.11"},
    {"automation_id": "other"}, {"generation": 4}, {"status": "RUNNING"}, {"status": "FAILED"},
    {"request_id": "other"}, {"invocation_id": str(uuid4())}, {"preview_invocation_id": str(uuid4())},
    {"request_sha256": "bad"}, {"error_code": "failed"}, {"invocation_json": {}},
])
def test_wrong_source_or_incomplete_records_never_return_an_amount(update):
    with pytest.raises(ToolProblem, match="未采用任何金额"):
        _read({**_row(), **update})


@pytest.mark.parametrize("update", [{"address": "另一条地址"}, {"weight": 29}, {"volume": 0.249}])
def test_exact_input_even_when_two_volumes_round_to_the_same_value(update):
    with pytest.raises(ToolProblem):
        _read(_row(), {**_ARGS, **update})


@pytest.mark.parametrize("field,value", [
    ("meta.observed_at", "not a date"), ("meta.evidence_refs", []), ("meta.write_outcome", "APPLIED"),
    ("meta.record_count", 99), ("meta.pagination_complete", False), ("data.request.address", "不同地址"),
    ("data.request.volume_entered", "0.249"), ("data.yunda.status", "failed"), ("data.yunda.quotes", []),
    ("data.yunda.quotes", [{"label": "韵达派送（一口价）", "delivery_method": "派送", "amount": "-1"}]),
    ("data.yunda.quotes", [{"label": "韵达派送（一口价）", "delivery_method": "派送", "amount": "nan"}]),
    ("data.yunda.quotes", [{"delivery_method": "未知", "amount": "10.0"}]),
])
def test_query_failure_missing_evidence_or_invalid_amount_cannot_fall_back(field, value):
    row = _row()
    target, *keys = field.split(".")
    part = row["result_json"][target]
    for key in keys[:-1]:
        part = part[key]
    part[keys[-1]] = value
    with pytest.raises(ToolProblem, match="未采用任何金额"):
        _read(row)


def test_upstream_diagnostics_are_not_in_errors():
    with pytest.raises(ToolProblem) as caught:
        _read(None, lookup=Mock(side_effect=RuntimeError("上游错误不得回显")))
    assert "不得回显" not in str(caught.value)


def test_actual_isolated_quote_package_result_shape(tmp_path, monkeypatch):
    # The existing host fixture replaces all platform transport before the
    # isolated plugin starts, then verifies its output using the real contracts.
    from tests.test_quote_prices_v2_packaged import INPUT, packaged_host
    from shared.redaction import redact_sensitive

    host, *_ = packaged_host(tmp_path, monkeypatch)
    host.execute(INPUT, operation="quote", entrypoint="console")
    assert host.verified_outcome.accepted
    row = _row(INPUT)
    row["result_json"] = redact_sensitive(host.verified_outcome.result.to_dict())
    for provider in ("ronghui", "yunda", "best"):
        result = _read(row, {**INPUT, "platform": provider, "invocation_id": _ID})
        actual = row["result_json"]["data"][provider]["quotes"]
        assert [x["amount"] for x in result["quotes"]] == [x["amount"] for x in actual]
