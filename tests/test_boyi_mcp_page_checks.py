"""Workstation to the reviewed original-page scripts, using local fixture documents only."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from mcp.shared.memory import create_connected_server_and_client_session as connect
import pytest

from agent.boyi_mcp import best_order, transport
from scripts import boyi_mcp_assistant as ui, boyi_mcp_page_checks as pages
from tests.test_boyi_mcp_daily import Private
from tests.test_boyi_mcp_lookup_amendment import _AFTER, _BEFORE, _NUMBERS
from tests.test_boyi_mcp_orders_client import BEST

_TARGET = {"waybill_no": BEST, "pages": {"sign": 1, "receipt": 2, "scan": 3}}
_CONTACT = {"platform": "best", "waybill_no": _NUMBERS["best"], "before": _BEFORE, "after": _AFTER, "page_id": 4}
_V5 = "https://v5.800best.com/baseService/"


def _private():
    private = Private()
    for spec in (best_order.TOOL, next(t for t in transport.TOOLS if t["name"] == "precheck_waybill_update")):
        private.names[spec["name"]] = SimpleNamespace(name=spec["name"], inputSchema=spec["inputSchema"],
                                                      annotations=SimpleNamespace(readOnlyHint=True))
    return private


def _original_pages():
    html = {}
    for kind, path, names, values in [
        ("sign", "signFor/query", ["签收状态", "录单件数", "已签件数", "未签件数"], ["已签收", "3", "3", "0"]),
        ("receipt", "others/podOrderManage", ["回单状态", "回单张数"], ["已返单", "1"]),
        ("scan", "scan/queryAll", ["扫描编号", "扫描时间", "扫描类型"], ["不可回显", "不可回显", "不可回显"]),
    ]:
        headings = "".join(f"<th>{s}</th>" for s in ["运单号"] + names)
        cells = "".join(f"<td>{s}</td>" for s in values)
        title = '<div class="ant-tabs-tab-active">扫描查询</div><div class="ant-tabs-tabpane-active">' if kind == "scan" else ""
        field = "扫描" if kind == "scan" else "运"
        html[_V5 + path] = f"""<!doctype html><meta charset="utf-8"><div class="g-container">{title}
        <textarea placeholder="可输入{field}单号回车换行"></textarea><button type="button">查询</button>
        <button type="button" onclick="window.saved=true">提交</button><div class="ant-table-scroll">
        <div class="ant-table-header"><table><thead><tr>{headings}</tr></thead></table></div>
        <div class="ant-table-body"><table style="width:100%"><tbody></tbody></table></div></div>
        <script>
        window.queries=0;
        document.querySelector('button').onclick=()=>{{
          window.queries++;
          let value=document.querySelector('textarea').value;
          document.querySelector('tbody').innerHTML='<tr><td>'+value+'</td>{cells}</tr>';
        }}
        </script>"""
    number = _CONTACT["waybill_no"]
    html[_V5 + "alterOrderAndReturnGoods/orderAlter"] = f"""<meta charset="utf-8"><div class="g-container">
        <input class="J_key-code" placeholder="输入运单号并回车" value="{number}">
        <label for="number">运单号</label><input id="number" readonly value="{number}">
        <label for="name">收件人姓名</label><input id="name" value="{_BEFORE['receiver_name']}">
        <label for="phone">收件人手机</label><input id="phone" value="{_BEFORE['receiver_phone']}">
        <button type="button" onclick="window.saved=true">提交修改</button></div>
        <script>window.interactions = [];
        for (let event of ['input','change','click','keydown','submit']) document.addEventListener(event,
          () => window.interactions.push(event),true);</script>"""
    return html


def test_signed_receipt_scans_and_contact_in_selected_offline_tabs():
    playwright = pytest.importorskip("playwright.async_api")

    async def run():
        async with playwright.async_playwright() as engine:
            if not Path(engine.chromium.executable_path).is_file():
                pytest.skip("needs local offline Chromium")
            browser = await engine.chromium.launch(headless=True)
            context = await browser.new_context(offline=True, service_workers="block")
            documents = _original_pages()
            blocked, calls, tabs = [], [], {}

            async def intercept(route):
                req = route.request
                if req.method == "GET" and req.url in documents and req.resource_type == "document":
                    return await route.fulfill(body=documents[req.url], content_type="text/html; charset=utf-8")
                blocked.append(req.resource_type)
                await route.abort()

            await context.route("**/*", intercept)
            for index, url in enumerate(documents, 1):
                tabs[index] = await context.new_page()
                await tabs[index].goto(url)

            async def evaluate(name, args):
                assert name == "evaluate_script" and args["dialogAction"] == "dismiss"
                calls.append(args["pageId"])
                data = await tabs[args["pageId"]].evaluate(args["function"])
                fenced = chr(96) * 3
                return SimpleNamespace(isError=False, content=[SimpleNamespace(
                    text=fenced + "json\n" + json.dumps(data, ensure_ascii=False) + "\n" + fenced)])

            private = _private()
            chrome = SimpleNamespace(call_tool=evaluate)
            async with ui.assistant(private, chrome=chrome) as server, connect(server) as client:
                catalog = {t.name: t for t in (await client.list_tools()).tools}
                assert all(catalog[k].annotations.readOnlyHint for k in (pages.CONTACT, pages.BEST))
                response = await client.call_tool(pages.BEST, _TARGET)
                assert not response.isError, response
                data = response.structuredContent
                assert data["status"] == "observed" and not data["complete"] and not data["submitted"], str(data["pages"])
                assert data["pages"]["sign"]["counts_consistent"] and not data["review"]
                assert data["pages"]["receipt"]["visible_facts"] == {"state": "已返单", "sheets": 1}
                assert data["pages"]["scan"]["visible_count"] == 1 and "不可回显" not in str(response)
                assert calls == [3, 1, 2]
                # A page with old results is never cleared or silently reused.
                stale = await client.call_tool(pages.BEST, {**_TARGET, "pages": {"sign": 1}})
                assert stale.structuredContent["review"] == ["sign"]
                for index in (1, 2, 3):
                    assert await tabs[index].evaluate("window.queries === 1 && !window.saved")
                for expected in ("current_matches_before", "current_matches_after"):
                    contact = await client.call_tool(pages.CONTACT, _CONTACT)
                    assert contact.structuredContent["status"] == expected
                    assert contact.structuredContent["saved_on_platform"] is None
                    assert not contact.structuredContent["platform_write"] and not contact.structuredContent["submitted"]
                    assert _BEFORE["receiver_name"] not in str(contact) and _AFTER["receiver_phone"] not in str(contact)
                    assert await tabs[4].evaluate("!window.interactions.length && !window.saved")
                    if expected == "current_matches_before":
                        await tabs[4].locator("#phone").evaluate("(el,v)=>{el.value=v}", _AFTER["receiver_phone"])
                del private.names[best_order.NAME]
                assert (await client.call_tool(pages.BEST, _TARGET)).isError
                assert calls == [3, 1, 2, 1, 4, 4]
                assert not private.writes and not blocked
                assert {name for name, _ in private.events} == {"query_tracking"}
            await browser.close()
    asyncio.run(run())


@pytest.mark.parametrize(("state", "total", "signed", "unsigned", "valid", "done"), [
    ("已签收", 3, 3, 0, True, True), ("部分签收", 3, 2, 1, True, False),
    ("已签收", 3, 2, 1, True, False), ("已签收", 0, 0, 0, False, False),
    ("签收", 3, 3, 1, False, False), ("异常签收", 3, 3, 0, True, False),
    (None, 3, 3, 0, None, False), ("签收", 3, 3, None, None, False),
])
def test_signed_counts_are_never_backfilled(state, total, signed, unsigned, valid, done):
    result = {"status": "row_matched", "visible_facts": {
        "state": state, "registered": total, "signed": signed, "unsigned": unsigned}}
    assert pages._observe("sign", result) is done
    assert result.get("counts_consistent") is valid


@pytest.mark.parametrize("case", ["missing", "no_data", "failed", "revoked", "changed", "conflict"])
def test_scope_and_tracking_before_best_tabs(monkeypatch, case):
    private = _private()
    authorized = private.list_tools
    called = []

    async def checked(*a, **kw):
        return {"status": "row_matched", "visible_facts": {"state": "已签收", "registered": 2,
                                                             "signed": 2, "unsigned": 0}}

    def dispatch(name, params):
        assert name == "query_tracking"
        if case == "failed":
            raise TimeoutError("不可回显")
        if case == "revoked":
            del private.names[best_order.NAME]
        if case == "no_data":
            return {**params, "data_status": "no_data", "scan_count": 0, "scans": [], "latest_status": None}
        return {**params, "data_status": "ok", "scan_count": 1, "scans": [{}],
                "waybill_no": _NUMBERS["best"] if case == "changed" else BEST, "latest_status": "未签收"}

    async def scope():
        called.append(1)
        return await authorized()

    if case == "missing":
        del private.names["query_tracking"]
    private.dispatch, private.list_tools = dispatch, scope
    query = AsyncMock(side_effect=checked)
    monkeypatch.setattr(pages.browser, "run_page_step", query)

    async def run():
        async with ui.assistant(private, chrome=object()) as server, connect(server) as client:
            result = await client.call_tool(pages.BEST, {**_TARGET, "pages": {"sign": 1}})
            if case == "missing":
                assert result.isError and not private.events
            else:
                assert not result.isError and "不可回显" not in str(result)
                data = result.structuredContent
                assert data["status"] == "needs_review" and not data["submitted"]
                if case == "conflict":
                    assert data["review"] == ["check_tracking_and_sign"]
                elif case == "revoked":
                    assert len(called) >= 2 and data["pages"]["sign"]["status"] == "access_unavailable"
                else:
                    assert data["pages"]["sign"]["status"] == "not_started"
            assert query.await_count == int(case == "conflict") and not private.writes

    asyncio.run(run())


def test_explicit_page_and_human_only_fields():
    async def run():
        private = _private()
        chrome = SimpleNamespace(call_tool=AsyncMock())
        async with ui.assistant(private) as server, connect(server) as client:
            assert not {pages.CONTACT, pages.BEST} & {s.name for s in (await client.list_tools()).tools}
        async with ui.assistant(private, chrome=chrome) as server, connect(server) as client:
            for patch in ({"page_id": 0}, {"mode": "stage_amendment"}, {"accept_price": True}, {"save": True},
                          {"after": {**_AFTER, "amount": 0}}, {"before": {**_BEFORE, "receiver_phone": "138****0000"}},
                          {"after": {**_AFTER, "receiver_address": "测试地址"}}):
                assert (await client.call_tool(pages.CONTACT, {**_CONTACT, **patch})).isError
            for selection in ({}, {"sign": 0}, {"price": 1}, {"amend": 1}, {"print": 2}, {"scan": 1, "sign": 1}):
                assert (await client.call_tool(pages.BEST, {**_TARGET, "pages": selection})).isError
            for patch in ({"after": _BEFORE}, {"after": {**_AFTER, "receiver_name": "新联系人"}}):
                reply = await client.call_tool(pages.CONTACT, {**_CONTACT, **patch})
                assert reply.structuredContent["status"] == "transfer_unavailable"
            assert not private.events
            chrome.call_tool.assert_not_awaited()
    asyncio.run(run())
