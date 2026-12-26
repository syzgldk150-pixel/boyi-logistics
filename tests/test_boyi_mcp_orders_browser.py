"""Run the reviewed transfer scripts in isolated Chromium documents without a network."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from mcp.shared.memory import create_connected_server_and_client_session as connect
import pytest

from agent.boyi_mcp import best_order, order_watch
from scripts import boyi_mcp_assistant as ui, boyi_mcp_orders as orders
from tests.test_boyi_mcp_orders_client import MESSAGE, _watch, local_client, quote_client

_URLS = {
    "best": "https://v5.800best.com/baseService/transOrder/networkProductOrder",
    "ronghui": "https://tms.ronghuiwl.com/module/index",
    "yunda": "https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html",
}
_FRAME = "https://tms.ronghuiwl.com/widget/home"
_PRICE = '<label for="observed">系统报价</label><input id="observed" value="￥0.00" readonly>'
_LOG = """<meta charset="utf-8"><script>
window.activity=[];
for (let event of ['click', 'submit', 'keydown', 'change','blur']) document.addEventListener(event,
  e => { window.activity.push(event); e.preventDefault(); }, true);
</script>"""


def _html():
    fields = ("SEND_MAN SEND_MAN_PHONE ACCEPT_MAN ACCEPT_MAN_PHONE ACCEPT_MAN_ADDRESS GOODS_NAME PIECE_NUMBER "
              "BILL_WEIGHT VOLUME BILL_CODE SEND_SITE_CODE").split()
    page = _LOG + "".join(f'<input type="text" id="{k}$text">' for k in fields)
    page += """<script>window.mini={ get(key) {
      const field=document.getElementById(key+"$text");
      return field && {type:"textbox",getValue:()=>field.value,setValue:v=>{field.value=v;}};
    }}</script>"""
    selectors = ("sendPhone code sendPerson acceptPersonDetail acceptPhone acceptAddressDetail amount "
                 "actualWeight cubic").split()
    best = _LOG + '<div role="tab" aria-selected="true">运单录入</div><form role="tabpanel" aria-hidden="false">'
    best += "".join(f'<input type="text" id="{key}">' for key in selectors)
    best += '<div class="ant-form-item"><label>货物名称</label><input type="text"></div>'
    yunda = _LOG + "".join(f'<input name="{key}" type="text">'
                           for key in ("LogisticsId", "BuyerAddress", "ItemName", "Piece", "GrossWeight", "Volume"))
    yunda += "".join(f'<input class="combogrid-f" textboxname="{key}">'
                     for key in ("SenderName", "SenderMobile", "BuyerName", "BuyerMobile"))
    yunda += """<script>
      window.jQuery = node => ({combogrid: (key, value) => {
        if (key==='textbox') return [node];
        if (key.startsWith("get")) return node.value;
        if (key.startsWith("set")) node.value=value;
      }});
      window.jQuery.fn = {combogrid: true};
    </script>"""
    return {_URLS["best"]: best + _PRICE + '<button>正式开单</button></form>',
            _URLS["ronghui"]: _LOG + '<div class="mini-tab-active">运单录入</div><iframe src="/widget/home"></iframe>',
            _FRAME: page + _PRICE, _URLS["yunda"]: yunda + _PRICE}


def test_intake_quote_fill_check_and_stop_on_three_original_page_contracts():
    playwright = pytest.importorskip("playwright.async_api")

    async def run():
        async with playwright.async_playwright() as engine, local_client() as local, quote_client() as (private, _):
            if not Path(engine.chromium.executable_path).is_file():
                pytest.skip("needs local offline Chromium")
            browser = await engine.chromium.launch(headless=True)
            context = await browser.new_context(offline=True, service_workers="block")
            calls, blocked = [], []
            pages = _html()
            async def intercept(route):
                req = route.request
                if req.method == "GET" and req.url in pages and req.resource_type == "document":
                    return await route.fulfill(body=pages[req.url], content_type="text/html; charset=utf-8")
                blocked.append(req.resource_type)
                await route.abort()
            await context.route("**/*", intercept)
            page = await context.new_page()

            async def evaluate(name, args):
                assert name == "evaluate_script" and args["pageId"] == 15 and args["dialogAction"] == "dismiss"
                data = await page.evaluate(args["function"])
                calls.append(data["status"])
                response = chr(96)*3 + "json\n" + json.dumps(data, ensure_ascii=False) + "\n" + chr(96)*3
                return SimpleNamespace(isError=False, content=[SimpleNamespace(text=response)])

            registrations = []

            async def list_tools():
                result = await private.list_tools()
                extra = [SimpleNamespace(name=spec["name"], inputSchema=spec["inputSchema"],
                         annotations=SimpleNamespace(readOnlyHint=spec["name"] not in order_watch.WRITES))
                         for spec in [*order_watch.TOOLS, best_order.TOOL]]
                return SimpleNamespace(nextCursor=None, tools=[*result.tools, *extra])

            async def tools(name, args):
                if name == "request_route_quotes":
                    return await private.call_tool(name, args)
                assert name == "register_transport_order"
                registrations.append(args["platform"])
                target = {k: args[k] for k in ("order_id", "platform")}
                return SimpleNamespace(isError=False, structuredContent=_watch(target, "waiting"))

            session = SimpleNamespace(call_tool=tools, list_tools=list_tools)
            browser_session = SimpleNamespace(call_tool=evaluate)
            for platform, url in _URLS.items():
                calls.clear()
                await page.goto(url)
                async def prepare():
                    row = dict(order_id=str(uuid4()), platform=platform, message=MESSAGE, page_id=15)
                    if platform == "yunda":
                        async with ui.assistant(session, chrome=browser_session) as host, connect(host) as client:
                            names = {t.name: t for t in (await client.list_tools()).tools}
                            assert not names[ui.PREPARE].annotations.readOnlyHint and "evaluate_script" not in names
                            result = await client.call_tool(ui.PREPARE, {"orders": [row]})
                            assert not result.isError and not result.meta and "虚构" not in result.content[0].text
                            return result.structuredContent["items"][0]
                    return await orders.prepare_order(local, session, **row, chrome=browser_session)
                order = await prepare()
                assert order["status"] == "human_price_and_issue", (order["step"], calls)
                assert calls == ["inspected", "human_required", "reviewed"]
                assert order["form"]["displayed_quote"] == "0.00"
                assert not order["submitted"] and not order["price_accepted"]
                async with ui.assistant(session, chrome=browser_session) as host, connect(host) as client:
                    args = {"platform": platform, "page_id": 15}
                    assert (await client.call_tool(ui.FORM, {**args, "mode": "fill"})).isError
                    check = await client.call_tool(ui.FORM, args)
                    assert check.structuredContent["status"] == "inspected"
                    review = await client.call_tool(ui.FORM, {**args, "message": MESSAGE})
                    assert review.structuredContent["displayed_quote"] == "0.00"
                    assert not review.structuredContent["price_accepted"] and "虚构" not in review.content[0].text
                    assert calls[-2:] == ["inspected", "reviewed"]
                for frame in page.frames:
                    assert await frame.evaluate("window.activity") == []
                if platform == "best":
                    await page.locator("#acceptPhone").evaluate("(el) => {el.value = '13900000001'}")
                    result = await prepare()
                    assert result["status"] == "needs_review" and result["form"]["status"] == "check_form"
                    assert calls[-1] == "blocked"
            assert registrations == ["ronghui", "yunda"]
            assert not blocked
            await browser.close()

    asyncio.run(run())
