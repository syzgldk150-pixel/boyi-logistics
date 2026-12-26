"""Passive structural comparison. The tab is synthetic and the inventory is isolated."""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.boyi_mcp import ToolProblem
from scripts import boyi_mcp_catalog as catalog
from scripts import boyi_mcp_client as client
from scripts import boyi_mcp_page as page
from tests.test_boyi_mcp_catalog import BEST, RH, YD, call, row, write

_JS = r"""
const {code,scenario,provider}=JSON.parse(require('fs').readFileSync(0,'utf8'));
const root = {querySelectorAll: s=>s.startsWith("button,") ? buttons:[]};
const base = {offsetWidth:1,offsetHeight:1,closest(){return null},getAttribute(){return null}};
const buttons = ["查询","导出","导出","查看","不得回显"].map(t=>({...base,innerText:t,disabled:t==="查看"}));
const url = {best:["v5.800best.com","/baseService/scan/queryAll"],ronghui:["tms.ronghuiwl.com","/module/index"],
 yunda:["kyinms.yunda56.com","/ky_inms/public/index.php/business/name"]}[provider];
const location={origin:"https://"+url[0],pathname:url[1],href:"https://"+url.join("")};
const tab={...base,innerText:scenario==="title"?"别的页面":"页面",href:location.href};
const frame={...base,contentWindow:{location:{origin:location.origin,pathname:"/widget/home"},document:root}};
const document={title:tab.innerText,querySelectorAll:s=>{
 if(s==="iframe")return [frame];
 if(s===".mini-tab-active" || s===".current > a")return scenario==="double"?[tab,tab]:[tab];
 if(s===".g-container")return [{...base,...root}];
 return root.querySelectorAll(s);
}};
if(scenario==="url")location.origin+=".invalid";
if(scenario==="foreign")frame.contentWindow.location.origin+=".invalid";
const window={};window.top=window;
if(scenario==="embedded")window.top={};
const fn=require("vm").runInNewContext("("+code+")",{document,location,window});
fn().then(result=>console.log(JSON.stringify(result)));
"""


def prepare(tmp_path, context, *rows):
    data = write(tmp_path / "pages.json", list(rows) or [
        row("分组/页面", "查询", "导出", "清空", "查看", context=context)])
    params = dict(context, entry_id=call(data, context=context)["rows"][0]["entry_id"])
    return data, params


@pytest.mark.parametrize("context", [BEST, RH, YD])
@pytest.mark.parametrize("case", ["ok", "title", "url", "embedded"])
def test_restricted_comparison(context, case, tmp_path):
    data, params = prepare(tmp_path, context)
    transfer = page.prepare(params, menu_path=data)
    code = transfer.pop("_form_transfer")["function"]
    for term in (".click(", ".value", "dispatchEvent", "localStorage", "fetch(", "innerHTML", "XMLHttpRequest"):
        assert term not in code
    proc = subprocess.run(["node", "-e", _JS], capture_output=True, text=True, check=True, timeout=5,
                          input=json.dumps(dict(code=code, provider=context["platform"], scenario=case)))
    assert "不得回显" not in proc.stdout
    result = page.project(json.loads(proc.stdout), transfer)
    assert not result["complete"] and not result["account_verified"] and not result["submitted"]
    if case == "ok":
        assert [x["observed"] for x in result["controls"]] == ["present", "ambiguous", "missing", "disabled"]
    else:
        assert result["status"] == "blocked"


@pytest.mark.parametrize("rows", [
    [row("财务管理/查询", "查询")], [row("系统管理/用户", "查询")], [row("业务/页面")],
    [row("其他/页面", "查询"), row("业务/页面", "查询")],
    [row("业务/页面", "查询", entry="e1")],
])
def test_no_ambiguous_or_sensitive_pages(tmp_path, rows):
    data, params = prepare(tmp_path, RH, *rows)
    with pytest.raises(ToolProblem):
        page.prepare(params, menu_path=data)


@pytest.mark.parametrize("variant", ["exact", "tampered", "expired", "different_scope", "bad_state", "count", "fake"])
def test_only_allow_local_template_and_known_statuses(monkeypatch, tmp_path, variant):
    data, params = prepare(tmp_path, BEST)
    monkeypatch.setattr(catalog, "_MENU", data)
    transfer = page.prepare(params)
    meta = {"boyiForm": transfer.pop("_form_transfer")}
    if variant == "tampered":
        meta["boyiForm"]["function"] += "bad"
    if variant == "expired":
        transfer["expires_ms"] = 1
    if variant == "different_scope":
        params["scope"] = "scope2"
    reply = SimpleNamespace(meta=meta, isError=False, structuredContent=transfer)
    boyi = SimpleNamespace(call_tool=AsyncMock(return_value=reply))
    obs = ["present"] * 4
    if variant == "bad_state":
        obs[-1] = "不得回显"
    if variant == "count":
        obs.pop()
    result = dict(status="compared", comparisons=obs, platform="yunda" if variant == "fake" else "best",
                  submitted=False, retry_allowed=False, arbitrary="不得回显")
    text = "```json\n" + json.dumps(result) + "\n```"
    browser = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(
        isError=False, content=[SimpleNamespace(text=text)])))
    output = asyncio.run(client.run_page_step(boyi, browser, page_id=2, tool=page.NAME, arguments=params))
    assert "不得回显" not in str(output)
    if variant in ("tampered", "expired", "different_scope"):
        assert output["status"] == "transfer_unavailable"
        browser.call_tool.assert_not_called()
    else:
        browser.call_tool.assert_awaited_once()
        assert output["status"] == ("compared" if variant == "exact" else "outcome_unknown")
