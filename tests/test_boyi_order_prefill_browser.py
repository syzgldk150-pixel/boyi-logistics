"""Owner inbox → signed Console selection → the shipped ZIP in offline Chromium."""
import asyncio
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from agent.boyi_mcp.order_draft import CREATE, Inbox
from agent.waybill_order.carrier import verified_carriers
from agent.waybill_order.quotes import project
from console.services.browser_extension_package import build_order_prefill_package
from tests.test_boyi_mcp_orders_browser import _URLS, _html
from tests.test_waybill_order_cards_mysql import PERSON, SESSION, case, eid  # noqa: F401
from tests.test_waybill_order_mysql import Quoter, pytestmark, store  # noqa: F401
from tests.test_waybill_platform_link_mysql import repository  # noqa: F401
from tests.test_waybill_source_coverage_mysql import database, manual_repository  # noqa: F401

MESSAGE = """收件人：示例乙 手机：13800000000 地址：示例市高新区样本路12号
发货人：测试甲 发货电话：13900000000 发货地址：测试市样本街8号
品名：配件 件数：2件 包装：纸箱 重量：30公斤 体积：0.12方"""
EXPECTED = ["测试甲", "13900000000", "示例乙", "13800000000", "示例市高新区样本路12号", "配件", "2", "30", "0.12"]


class ThreeQuotes(Quoter):
    async def fetch(self, caller, inputs, request_id, *, progress=None):
        result = await super().fetch(caller, inputs, request_id)
        assert inputs == {"address": EXPECTED[4], "weight": 30, "volume": 0.12}
        rows = {
            key: {"status": "success",
                  "quotes": [{"label": label, "product_name": label, "amount": "0.00",
                              "delivery_method": "派送", "site_name": "演练站"}],
                  "delivery_notices": {"派送": {"scope": "ticket", "lines": [], "site": "演练站"}}}
            for key, label in (("yunda", "韵达派送（一口价）"), ("best", "演练产品"), ("ronghui", "融惠达"))
        }
        return {**result, "accounts": {k: "fixture-" + k for k in rows}, "providers": project(rows)}


async def check_forms(page, case, order_id):
    with ZipFile(BytesIO(build_order_prefill_package()[0])) as archive:
        script = archive.read("extension/form.js").decode()

    async def console(action, **args):
        reply = await case.tools.console({"action": action, "id": order_id, **args}, SESSION, eid(), 30)
        assert reply["ok"], reply["error"]
        return reply["data"]

    first = await console("status")
    assert first["from_codex"] and first["phase"] == "draft" and not case.quoter.calls
    current = await console("quote", version=first["version"], fields=first["fields"])
    for platform, url in _URLS.items():
        offer, = next(p["offers"] for p in current["providers"] if p["platform"] == platform)
        current = await console("select", version=current["version"], offer=offer["id"])
        assert current["prefill_platform"] == platform and not current["can_confirm"]
        data = await console("prefill", version=current["version"], offer=offer["id"])
        assert data["platform"] == platform and sorted(data["fields"].values()) == sorted(EXPECTED)
        await page.goto(url)
        await page.add_script_tag(content=script)
        params = {"platform": platform, "before": {}, "after": {}}
        for mode, status in (("inspect", "inspected"), ("fill", "human_required"), ("review", "reviewed")):
            result = await page.evaluate("p => runOrderForm({...p, expires: Date.now() + 10000})",
                                         {**params, "mode": mode})
            assert result["status"] == status and result["submitted"] is False
            if mode == "inspect":
                assert not result["has_number"] and set(result["available"]) == data["fields"].keys()
                params["after"] = data["fields"]
            elif mode == "review":
                assert set(result["verified_fields"]) == data["fields"].keys() and result["quote_accepted"] is False
        for frame in page.frames:
            assert await frame.evaluate("window.activity") == []
        assert (await console("status"))["version"] == current["version"]
    assert case.quoter.calls == 1 and not case.platform.count and not case.messages.cards


def test_inbox_to_three_browsers_without_quotes_from_codex_or_any_submit(case):  # noqa: F811
    playwright = pytest.importorskip("playwright.async_api")

    async def run():
        async with playwright.async_playwright() as engine:
            if not Path(engine.chromium.executable_path).is_file():
                pytest.skip("needs local offline Chromium")
            browser = await engine.chromium.launch(headless=True)
            context = await browser.new_context(offline=True, service_workers="block")
            pages, blocked = _html(), []

            async def intercept(route):
                req = route.request
                if req.method == "GET" and req.resource_type == "document" and req.url in pages:
                    return await route.fulfill(body=pages[req.url], content_type="text/html; charset=utf-8")
                blocked.append(req.resource_type)
                await route.abort()

            await context.route("**/*", intercept)
            case.workflow.carriers = verified_carriers()
            case.quoter = case.workflow.quotes = ThreeQuotes()
            grant = replace(case.identity.current, agent={"business.query": "direct"})
            handoff = await Inbox(case.store, "draft-test", 7, PERSON).execute(
                CREATE, {"transfer_id": eid(), "message": MESSAGE}, grant)
            assert handoff["status"] == "draft_verified" and not handoff["missing"]
            await check_forms(await context.new_page(), case, handoff["order_id"])
            assert not blocked
            await browser.close()

    asyncio.run(run())
