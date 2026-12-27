"""Fictional coverage rules; no navigation, label allocation or business write."""
from copy import deepcopy

import pytest

from service_v2_plugins.quote_prices_v2.payload import best, ronghui, yunda
from service_v2_plugins.quote_prices_v2.payload.common import QuoteError, quote_inputs
from tests import test_quote_best_v2 as bs
from tests import test_quote_ronghui_v2 as rh
from tests import test_quote_yunda_v2 as yd


def _yun(weight, volume_weight, *, switch="0", always=0, threshold=300):
    site = {**yd.SITE, "WeightSurcharge": threshold, "SpecialArea": {
        "虚构园区东门": {"remark": "按票另询，请联系网点", "charge_type": 1, "is_limit_length_weight": always},
        "站点备注": {"remark": "仅限工作日", "charge_type": 0}}}
    page = yd.page_html() + (f'<script>var $ShowSurchargeSpecialArea = "{switch}";</script>' if switch else "")
    return yunda.quote(yd.Client(html=page, replacements={
        "yunda_address": {"info": 1, "data": {"fictional": site}},
        "yunda_weight": {"info": 1, "data": volume_weight, "Tfr": 100, "Del": 100, "CheckBulkCargo": 0},
    }), {**yd.REQUEST, "weight": str(weight)})


@pytest.mark.parametrize("real,vol,show,always,scope,visible", [
    (30, 50, "0", 0, "ticket", False), (300, 50, "0", 0, "ticket", False),
    (301, 50, "0", 0, "ticket", True), (30, 301, "0", 0, "ticket", True),
    (30, 5, "1", 0, "ticket", True), (30, 5, "0", 1, "ticket", True),
    (30, 5, "", 0, "unverified", False),
])
def test_yunda_current_selection_controls_visibility_only(real, vol, show, always, scope, visible):
    result = _yun(real, vol, switch=show, always=always)
    for mode in ("自提", "派送"):
        row = result["delivery_notices"][mode]
        assert row["scope"] == scope
        assert row["lines"] == (["虚构园区东门　按票另询，请联系网点"] if visible else [])
    assert {item["amount"] for item in result["quotes"]} == {"12.39"}


def _best():
    client = bs.FakeClient()
    areas = client.responses["best_address"]["vo"]["siteRelatedInfoVo"]["specialAreaList"]
    areas.append({"id": 123, "isMatchUp": True, "specialAreaName": "测试园区", "standardAddress": "虚构园区一号",
                  "selectDispatchDetailTypes": ["DISP", "DOOR_SELF"], "chargesStandard": 0,
                  "remark": "免收条件由现场核实", "unrelated": "不应复制"})
    return client, areas


def test_best_explicit_service_keeps_the_note_and_uses_the_new_platform_measurement():
    client, _ = _best()
    with pytest.raises(QuoteError) as failure:
        best.quote(client, bs.INPUT)
    notice = failure.value.delivery_notices["派送"]
    assert [o["label"] for o in notice["choices"]] == ["派送", "门口自提"]
    assert any("收费标准：0" in s for s in notice["lines"])
    assert any("免收条件" in s for s in notice["lines"])
    assert not [call for call in client.calls if call[0] == "best_quote"]
    selected = notice["choices"][1]["value"]
    result = best.quote(client, quote_inputs({**bs.INPUT, "best_service": selected}))
    calls = [data for name, data, _ in client.calls if name == "best_quote"]
    assert len(calls) == 1 and calls[0]["specialAreaVo"]["dispatchDetailType"] == "DOOR_SELF"
    assert "unrelated" not in calls[0]["specialAreaVo"]
    assert [row["amount"] for row in result["quotes"]] == ["96.25"]
    assert result["delivery_notices"]["派送"]["selected"] == selected


@pytest.mark.parametrize("effect", ["changed", "duplicate", "invalid_code", "not_matched"])
def test_best_ambiguous_or_stale_service_never_selected(effect):
    client, areas = _best()
    if effect == "changed":
        areas[0]["id"] += 1
    elif effect == "duplicate":
        areas.append(deepcopy(areas[0]))
    elif effect == "invalid_code":
        areas[0]["selectDispatchDetailTypes"].append("UNKNOWN")
    else:
        areas[0]["isMatchUp"] = False
    with pytest.raises(QuoteError):
        best.quote(client, {**bs.INPUT, "best_service": "1.123.DISP"})
    assert not [call for call in client.calls if call[0] == "best_quote"]


def test_ronghui_site_notice_cannot_be_mistaken_for_a_confirmed_ticket_surcharge():
    client = rh.FakeClient()
    client.responses["ronghui_site_info"][0]["SPECSERVICE_RANGE"] = "测试甲地 按票\n测试乙地 请另询"
    result = ronghui.quote(client, rh.INPUT)
    assert result["delivery_notices"]["派送"]["scope"] == "site"
    assert result["delivery_notices"]["派送"]["lines"][0].endswith("测试甲地 按票\n测试乙地 请另询")
