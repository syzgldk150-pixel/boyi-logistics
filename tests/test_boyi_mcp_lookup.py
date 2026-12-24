"""Single-ticket lookup in isolated page doubles. No browser, network or customer data."""
import json
import subprocess

import pytest

from agent.boyi_mcp import ToolProblem
from scripts.boyi_mcp_forms import execute

_NAME = "prepare_waybill_lookup"
_RH = {"platform": "ronghui", "mode": "locate", "purpose": "amend", "waybill_no": "R90000000001"}


@pytest.mark.parametrize("extra", [
    {"mode": "inspect"}, {"waybill_no": "R900000000010001"}, {"waybill_no": "R90000000001\nR90000000002"},
    {"account": "other"}, {"platform": "yunda", "purpose": "print"}, {"price": 0}, {"submit": True},
    {"purpose": "pay"}, {"selector": "#save"}, {"url": "https://example.invalid"}, {"mode": "edit"},
])
def test_no_arbitrary_route_selector_price_or_write(extra):
    with pytest.raises(ToolProblem):
        execute(_NAME, {**_RH, **extra})


def test_only_verified_pages():
    for platform, scope in {
        "ronghui": ("amend", "receipt", "print"),
        "yunda": ("amend", "receipt", "incoming_receipt"),
        "best": ("amend", "print", "receipt", "sign"),
    }.items():
        for purpose in scope:
            response = execute(_NAME, {"platform": platform, "mode": "inspect", "purpose": purpose})
            assert response["status"] == "prepared" and response["executed"] is False
            assert response["page"] and response["_form_transfer"]["function"].startswith("async () =>")


_PAGE = r"""
const vm = require("node:vm");
const {code, scenario} = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const location = {origin:"https://tms.ronghuiwl.com", pathname:"/module/index"};
const search = {n:scenario==="conflict"?"other":"",getValue(){return this.n},setValue(n){this.n=n},
                getEnabled:()=>true,el:{offsetWidth:1}};
let rows = scenario==="previous"?[{}]:[], clicks=0;
const grid = {getColumns:()=>[{field:"BILL_CODE"}],getData:()=>rows,getTotalCount:()=>rows.length};
const button={offsetWidth:1,innerText:scenario==="wrongButton"?"提交修改":"查询",click(){
  clicks++;
  if(scenario!=="timeout") rows=[{BILL_CODE:scenario==="wrongRow"?"other":search.n}];
  if(scenario==="multiple") rows.push(rows[0]);
}};
const frame = {offsetWidth:1, contentWindow:{location:{origin:location.origin,pathname:"/widget/home"},
  mini:{get:key=>({searchOrderInput:search,datagrid:grid})[key]},
  document:{querySelectorAll:s=>s==="#searchBtn.mini-button"?[button]:[]}}};
const document = {querySelector:()=>({innerText:"运单基础资料修改"}),querySelectorAll:()=>[frame]};
const window={}; window.top=window;
if(scenario==="wrongHost") location.origin="https://example.invalid";
const fn=vm.runInNewContext("("+code+")",{window,location,document,setTimeout:f=>f()});
fn().then(result=>console.log(JSON.stringify({result,clicks})));
"""


@pytest.mark.parametrize("case,count,status", [
    ("unique", 1, "row_matched"), ("previous", 0, "blocked"), ("conflict", 0, "blocked"),
    ("wrongButton", 0, "blocked"), ("multiple", 1, "unverified"), ("wrongRow", 1, "unverified"),
    ("timeout", 1, "unverified"), ("wrongHost", 0, "blocked"),
])
def test_query_once_and_require_a_unique_visible_match(case, count, status):
    response = execute(_NAME, _RH)
    script = response.pop("_form_transfer")["function"]
    assert _RH["waybill_no"] not in json.dumps(response)
    process = subprocess.run(["node", "-e", _PAGE], text=True, capture_output=True, check=True, timeout=10,
                             input=json.dumps({"code": script, "scenario": case}))
    output = json.loads(process.stdout)
    assert output["clicks"] == count and output["result"]["status"] == status
    assert output["result"]["submitted"] is False
    assert _RH["waybill_no"] not in process.stdout


@pytest.mark.parametrize("case", ["normal", "tamper", "expired", "missing_meta", "lost", "unexpected", "other_platform"])
def test_client_forwards_only_the_local_verified_template(case):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from scripts.boyi_mcp_client import run_page_step

    generated = execute(_NAME, _RH)
    meta = {"boyiForm": generated.pop("_form_transfer")}
    reply = SimpleNamespace(meta=meta, structuredContent=generated, isError=False)
    if case == "tamper":
        meta["boyiForm"]["function"] += "unexpected"
    if case == "expired":
        generated["expires_ms"] = 1
    if case == "missing_meta":
        reply.meta = None
    boyi = SimpleNamespace(call_tool=AsyncMock(return_value=reply))
    projected = {"status": "unexpected" if case == "unexpected" else "row_matched",
                 "submitted": False, "platform": "best" if case == "other_platform" else "ronghui",
                 "query_sent": True, "untrusted": "不得回显"}
    body = SimpleNamespace(text="```json\n" + json.dumps(projected) + "\n```")
    chrome = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(isError=False, content=[body])))
    if case == "lost":
        chrome.call_tool.side_effect = TimeoutError("不得回显")
    result = asyncio.run(run_page_step(boyi, chrome, page_id=7, tool=_NAME, arguments=_RH))
    assert result["retry_allowed"] is False and "不得回显" not in str(result)
    if case in ("tamper", "expired", "missing_meta"):
        assert result["status"] == "transfer_unavailable"
        chrome.call_tool.assert_not_called()
    else:
        chrome.call_tool.assert_awaited_once_with("evaluate_script", {
            "pageId": 7, "function": meta["boyiForm"]["function"], "waitForStableDom": False, "dialogAction": "dismiss"})
        assert result["status"] == ("row_matched" if case == "normal" else "outcome_unknown")
