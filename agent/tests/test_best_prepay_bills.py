"""Synthetic V5 tables and callback validation, never reading workstation or production state."""
from types import SimpleNamespace
import json

import pytest

from agent.tms_runtime import best_prepay_bills as best
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.platform_prepay_bills import validate_query
from agent.tms_runtime.session_best_adapter import BEST_ORIGIN, BEST_SITE_PATH, best_site_scope

SCOPE = {"userVo": {"companyId": 15}, "siteVo": {"id": 5, "companyId": 15, "companyTreePath": "9|13|15"}}
QUERY = {"platform": "best", "account_id": "best_default", "action": "summary",
         "start": "2026-01-01", "end": "2026-01-02"}


def resp(data):
    return SimpleNamespace(status_code=200, text=json.dumps(data), json=lambda: data)


def context(profile=None, callback="shippingContext"):
    r = resp(profile or SCOPE)
    r.text = f"{callback}({r.text});"
    return r


def row(i):
    return {"id": i, "siteId": 5, "franchiseeId": 15, "priceType": "测试分类", "balanceType": "测试类型",
            "balanceBefore": "10.20", "balanceAfter": "10.30", "money": 0.1, "calTime": "2026-01-01 12:00:00",
            "internalTrace": "unavailable"}


class Fake:
    def __init__(self, count=2):
        self.count = count
        self.params = []
        self.site = SCOPE
        self.fault = lambda r: None

    def request_original_page(self, method, url, *, response_consumer, timeout, allow_redirects, **kwargs):
        assert not allow_redirects and timeout <= 40
        if url.endswith(best.BEST_MENU_PATH):
            nodes = [{"isLeaf": True, "value": v[0], "data": {"webParam3": v[1], "hasAuth": False,
                      "hide": False, "isEnable": True, "isOffLine": False}} for v in best._PATHS.values()]
            return response_consumer(resp({"code": 200, "vo": {"menuTreeNode": {"children": nodes}}}))
        if url == BEST_ORIGIN + BEST_SITE_PATH:
            assert method == "GET" and kwargs["params"] == {"jsonpCallback": "shippingContext"}
            return response_consumer(context(self.site))
        assert method == "POST"
        params = kwargs["json"]
        self.params.append(params)
        if url.endswith(best._COMPANIES):
            assert params["ids"] == ["9", "13", "15"]
            return response_consumer(resp({"code": 200, "pageList": {"count": 3, "list": [
                {"id": 9, "name": "甲", "grantAbility": True}, {"id": 13, "name": "乙", "grantAbility": True},
                {"id": 15, "name": "本网点", "grantAbility": False}]}}))
        assert params["exportFull"] is False
        page, size = params["currentPage"], params["pageSize"]
        if url.endswith(best._PATHS["balance"][2]):
            assert params["franchiseeId"] == 15 and params["licenseesId"] in (9, 13)
            rows = [] if params["licenseesId"] == 9 else [dict(row(1), licenseesId=13, money="0.00")]
            total = len(rows)
        else:
            assert url.endswith(best._PATHS["detail"][2])
            assert params["companyId"] == 15 and params["dateStart"] == "2025-12-31T16:00:00.000Z"
            assert params["dateEnd"] == "2026-01-02T15:59:59.999Z"
            rows = [row(i+1) for i in range((page-1)*size, min(self.count, page*size))]
            total = self.count
        block = {"count": total, "list": rows, "currentPage": page, "pageSize": size}
        self.fault(block)
        return response_consumer(resp({"code": 200, "pageList": block}))


def execute(monkeypatch, source, **args):
    monkeypatch.setattr(best, "get_session_broker", lambda _: source)
    return best.best_bills("best_default", validate_query({**QUERY, **args}), timeout_sec=30)


def test_new_page_detail_balance_and_full_reconciliation(monkeypatch):
    fake = Fake(301)
    result = execute(monkeypatch, fake)
    assert len(fake.params) == 2
    assert result["transaction_count"] == 301 and result["rows"][0]["income"] == "30.1"
    assert "internalTrace" not in json.dumps(result)
    result = execute(monkeypatch, fake, action="detail", page_size=20, page=2)
    assert len(result["rows"]) == 20 and result["total"] == 301 and result["page"] == 2
    assert execute(monkeypatch, Fake(0))["rows"] == []
    result = execute(monkeypatch, fake, action="balance")
    assert result["centers"] == [{"center": "甲", "count": 0}, {"center": "乙", "count": 1}]
    assert result["rows"][0]["money"] == "0.00"


@pytest.mark.parametrize("change", [
    lambda d: d.update(count=0), lambda d: d.update(currentPage=3), lambda d: d["list"][0].update(franchiseeId=7),
    lambda d: d["list"][0].update(id=2), lambda d: d["list"][0].update(balanceAfter="11"),
    lambda d: d["list"][0].update(calTime="2026-01-03 00:01:00"), lambda d: d["list"][0].update(siteId=9),
    lambda d: d.update(list=[]),
])
def test_bad_page_stops_the_whole_account(monkeypatch, change):
    source = Fake()
    source.fault = change
    with pytest.raises(DirectBusinessError):
        execute(monkeypatch, source)


@pytest.mark.parametrize("delta", [
    {"filters": {}}, {"date_type": "BALANCE_DATE"}, {"account_id": "price_default"}, {"action": "export"},
    {"action": "detail", "page_size": 300}, {"companyId": 1}, {"start": "2025-11-01"},
])
def test_no_untrusted_filter_or_binding(delta):
    with pytest.raises(DirectBusinessError):
        validate_query({**QUERY, **delta})


def test_bound_identity_jsonp_strict_callback():
    assert best_site_scope(context(), require_company=True) == ("5", 15, ("9", "13", "15"))
    fake = context()
    fake.text += "other()"
    for r in [fake, context(callback="notMine"), context({**SCOPE, "userVo": {"companyId": 7}}),
              context({**SCOPE, "siteVo": {**SCOPE["siteVo"], "companyTreePath": "9|15|15"}})]:
        with pytest.raises(TMSAuthStateError):
            best_site_scope(r, require_company=True)
