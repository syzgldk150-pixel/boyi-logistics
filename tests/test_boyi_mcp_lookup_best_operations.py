"""Synthetic V5 pages for the single-ticket scan and two problem tabs."""
from __future__ import annotations

import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.boyi_mcp import ToolProblem
from scripts.boyi_mcp_client import run_page_step
from scripts.boyi_mcp_forms import execute
from tests.test_boyi_mcp_forms_review import _parsed

_TOOL = "prepare_waybill_lookup"
_NUMBER = "82900000001"
_PURPOSES = ("scan", "problem_received", "problem_reported")
_KNOWN = ["未处理", "处理中", "已处理", "未回复", "已回复", "待回复", "已完结", "待处理"]
_NODE = r"""
const vm = require("node:vm");
const {locate, inspect, number, purpose, known} = JSON.parse(require("node:fs").readFileSync(0,"utf8"));
const scan = purpose === "scan";
const roles = {scan:"扫描查询",problem_received:"我是接收方",problem_reported:"我是登记方"};
async function trial(test) {
  const url = {origin:"https://v5.800best.com", pathname:scan?
    "/baseService/scan/queryAll":"/examineAndException/others/problemHandle"};
  if(test==="wrongOrigin") url.origin="https://example.invalid";
  if(test==="wrongPath") url.pathname+="/other";
  const window={};
  window.top = test==="embedded"?{}:window;
  let now = Date.now(), clicks=0, inputs=0, writes=0, actions=0;
  const element = (options={}) => ({offsetWidth:1,...options});
  const container = items => element({querySelectorAll:key=>items[key]||[]});
  let labels = scan?["运单号","扫描编号","扫描时间","扫描类型"]:["登记单号","运单编号","具体问题","回复类型","处理状态"];
  if(test==="badHeader") labels[2]="其他列";
  if(test==="badOrder") labels.reverse();
  if(test==="duplicateNumber") labels.push(scan?"运单编号":"运单号");
  if(test==="duplicateState") labels.push("处理状态");
  if(test==="missingNumber") labels[scan?0:1]="非运单列";
  const header = element({children:labels.map(innerText=>({innerText,colSpan:test==="merged"?2:1}))});
  const row = (bill,state) => element({children:labels.map(label=>({
    innerText: ["运单号","运单编号"].includes(label)?bill:
      label==="处理状态"?state:"站点姓名及电话不得回显"}))});
  let rows = test==="previous"?[row(number,"待回复")]:[];
  const body = element({querySelectorAll:s=>s==="tr"?[...rows,element({offsetWidth:0})]:[]});
  const scroll=container({".ant-table-header thead tr:first-child":[header],
    ".ant-table-body tbody":[body]});
  class HTMLTextAreaElement {
    constructor() {
      this.tagName="TEXTAREA";this.offsetWidth=1;this.readOnly=test==="locked";
      this._value=test==="conflict"?"82900000002":test==="same"?number:"";
    }
    set value(value) {writes++;this._value=value;}
    get value() {return this._value;}
    dispatchEvent(evt) {
      if(evt.type!=="input"||!evt.bubbles)actions++;
      inputs++;
      if(test==="autoSearch")rows=[row(number,"待处理")];
    }
  }
  const field = new HTMLTextAreaElement();
  const tab = element({innerText:test==="wrongRole"?
    (purpose==="problem_reported"?"我是接收方":"我是登记方"):roles[purpose]});
  const search = element({innerText:test==="badButton"?"处理":" 查 询 ",disabled:test==="disabled",click(){
    clicks++;
    if(test==="lost")throw new Error("原站错误不得回显");
    if(test==="empty")return;
    const n = test==="limit"?200:test==="tooMany"?201:test==="one"?1:known.length+1;
    rows = Array.from({length:n}, (_,i)=>row(test==="mixed"&&i===1?"82900000002":number,
      known[i]||"未公开状态不得回显"));
    if(test==="missingCell")rows[0].children=[];
    if(test==="changedRole")tab.innerText="其他页签";
    if(test==="routeAfter")url.pathname+="/other";
    if(test==="expireAfter")now=Number.MAX_SAFE_INTEGER;
  }});
  const other = element({innerText:"登记问题件",click(){actions++;}});
  const buttons = test==="twoButtons"?[other,search,search]:[other,search];
  const placeholder = scan?'textarea[placeholder^="可输入扫描单号回车换行"]':'textarea[placeholder^="可输入运单号回车换行"]';
  const pane = container({[placeholder]:test==="wrongField"?[]:[field],
    'button[type="button"]':buttons,".ant-table-scroll":[scroll]});
  const root = container({".ant-tabs-tab-active":test==="twoTabs"?[tab,tab]:[tab],
    ".ant-tabs-tabpane-active":test==="twoPanes"?[pane,pane]:[pane]});
  const document=container({".g-container":[root]});
  const env = {window,document,location:url,HTMLTextAreaElement,Date:{now:()=>now},
    Event:class{constructor(type,opts){this.type=type;this.bubbles=opts.bubbles;}},
    setTimeout(cb){
      if(test==="expired")now=Number.MAX_SAFE_INTEGER;
      if(test==="inputChanged")field._value="other";
      if(test==="routeBefore")url.pathname+="/other";
      cb();
    }};
  const code = test==="inspect"?inspect:locate;
  const result = await vm.runInNewContext("("+code+")()", env, {timeout:1000});
  return {clicks,inputs,writes,actions,result};
}
(async()=>{
  const results={};
  const cases=["inspect","one","normal","limit","tooMany","same","mixed","empty","previous","autoSearch",
    "wrongOrigin","wrongPath","wrongRole","twoTabs","twoPanes","badHeader","merged","missingNumber","badButton",
    "twoButtons","disabled","wrongField","locked","conflict","inputChanged","expired","embedded","lost",
    "duplicateNumber","routeBefore","routeAfter","expireAfter","missingCell","changedRole",scan?"badOrder":"duplicateState"];
  for (const test of cases) results[test]=await trial(test);
  process.stdout.write(JSON.stringify(results));
})().catch(err=>{console.error(err.stack);process.exitCode=1;});
"""


def _args(purpose):
    return {"mode": "locate", "purpose": purpose, "platform": "best", "waybill_no": _NUMBER}


@pytest.fixture(scope="module", params=_PURPOSES)
def page(request):
    purpose = request.param
    args = _args(purpose)
    scripts = {}
    for mode in ("locate", "inspect"):
        values = args if mode == "locate" else {"mode": mode, "platform": "best", "purpose": purpose}
        prepared = execute(_TOOL, values)
        scripts[mode] = prepared.pop("_form_transfer")["function"]
        assert prepared["executed"] is False and _NUMBER not in str(prepared)
    proc = subprocess.run(["node", "-e", _NODE], input=json.dumps({
        **scripts, "number": _NUMBER, "purpose": purpose, "known": _KNOWN,
    }), capture_output=True, text=True, timeout=12)
    assert proc.returncode == 0, proc.stderr
    assert _NUMBER not in proc.stdout and "不得回显" not in proc.stdout
    result = json.loads(proc.stdout)
    for item in result.values():
        assert item["inputs"] == item["writes"] <= 1 and item["clicks"] <= 1 and not item["actions"]
        assert item["result"]["submitted"] is False
    return args, result


def test_correct_role_header_and_input_only(page):
    args, cases = page
    assert cases["inspect"]["result"]["status"] == "inspected"
    assert cases["inspect"]["writes"] == cases["inspect"]["clicks"] == 0
    for name in ("wrongOrigin", "wrongPath", "wrongRole", "twoTabs", "twoPanes", "badHeader", "merged",
                 "missingNumber", "badButton", "twoButtons", "wrongField", "locked", "embedded",
                 "duplicateNumber", "previous", "conflict", "badOrder" if args["purpose"] == "scan" else "duplicateState"):
        assert cases[name]["result"]["status"] == "blocked", name
        assert cases[name]["clicks"] == cases[name]["writes"] == 0


def test_no_retry_or_assumed_success(page):
    args, cases = page
    for name in ("autoSearch", "inputChanged", "expired", "disabled", "routeBefore"):
        assert cases[name]["clicks"] == 0
        assert cases[name]["result"]["status"] == "blocked"
    for name in ("tooMany", "mixed", "empty", "lost", "missingCell", "changedRole", "routeAfter", "expireAfter"):
        assert cases[name]["clicks"] == 1
        projection = _parsed(cases[name]["result"], args)
        assert projection == {"status": "unverified", "retry_allowed": False,
                              "submitted": False, "query_attempted": True}


def test_one_to_many_only_counts_visible_rows_and_maps_known_states(page):
    args, cases = page
    scan = args["purpose"] == "scan"
    for name, size in (("one", 1), ("normal", len(_KNOWN) + 1), ("same", len(_KNOWN) + 1), ("limit", 200)):
        assert cases[name]["clicks"] == 1 and cases[name]["writes"] == int(name != "same")
        answer = _parsed(cases[name]["result"], args)
        assert answer["status"] == ("scans_matched" if scan else "problems_matched")
        assert answer["visible_count"] == size and answer["complete"] is False
        if scan:
            assert "states" not in answer
        else:
            assert answer["states"] == (_KNOWN + [None] * size)[:size]


@pytest.mark.parametrize("override", [
    {"visible_count": 0}, {"visible_count": 201}, {"visible_count": True}, {"visible_count": "1"},
    {"complete": True}, {"complete": 0}, {"retry_allowed": True}, {"query_sent": False}, {"submitted": True},
    {"status": "row_matched"}, {"status": "number_staged"}, {"platform": "ronghui"}, {"purpose": "sign"},
])
def test_reject_forged_page_counts_or_outcomes(page, override):
    args, cases = page
    with pytest.raises(ValueError):
        _parsed({**cases["one"]["result"], **override}, args)


def test_reject_cross_tab_and_untrusted_status_text(page):
    args, cases = page
    result = cases["one"]["result"]
    for other in set(_PURPOSES) - {args["purpose"]}:
        with pytest.raises(ValueError):
            _parsed(result, _args(other))
    if args["purpose"] != "scan":
        for forged in ([], ["已处理", "未回复"], "已处理", ["第三方页面内容不得回显"], [False]):
            with pytest.raises(ValueError):
                _parsed({**result, "states": forged}, args)


@pytest.mark.parametrize("bad", [
    {"platform": "yunda"}, {"platform": "ronghui"}, {"waybill_no": _NUMBER + "001"},
    {"waybill_no": _NUMBER + "\n" + _NUMBER}, {"waybill_no": ""}, {"mode": "inspect"}, {"action": "write"},
    {"mode": "stage_amendment"}, {"price": "1"}, {"submit": True}, {"selector": "other"},
])
@pytest.mark.parametrize("purpose", _PURPOSES)
def test_single_explicit_best_main_number_only(purpose, bad):
    with pytest.raises(ToolProblem):
        execute(_TOOL, {**_args(purpose), **bad})


def test_client_binds_selected_tab_and_drops_extra_raw_data(page):
    args, cases = page
    prepared = execute(_TOOL, args)
    private = prepared.pop("_form_transfer")
    response = SimpleNamespace(isError=False, meta={"boyiForm": private}, structuredContent=prepared)
    boyi = SimpleNamespace(call_tool=AsyncMock(return_value=response))
    for invalid in (False, True):
        values = {**cases["normal"]["result"], "extra": "不得回显", "visible_count": 0 if invalid else len(_KNOWN) + 1}
        fence = chr(96) * 3
        body = SimpleNamespace(text=fence + "json\n" + json.dumps(values) + "\n" + fence)
        chrome = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(isError=False, content=[body])))
        actual = asyncio.run(run_page_step(boyi, chrome, page_id=7, tool=_TOOL, arguments=args))
        chrome.call_tool.assert_awaited_once_with("evaluate_script", {
            "pageId": 7, "function": private["function"], "waitForStableDom": False, "dialogAction": "dismiss",
        })
        assert "不得回显" not in str(actual) and _NUMBER not in str(actual)
        assert actual["retry_allowed"] is False
        assert actual["status"] == ("outcome_unknown" if invalid else cases["normal"]["result"]["status"])

_FACTS = r"""
const {source, purpose, number, variant} = JSON.parse(require("node:fs").readFileSync(0,"utf8"));
const window={};window.top=window;
const sign = purpose==="sign";
const location={origin:"https://v5.800best.com",pathname:"/baseService/"+(sign?"signFor/query":"others/podOrderManage")};
const container = nodes => ({offsetWidth:1,querySelectorAll:s=>nodes[s]||[]});
let rows=[], clicks=0;
const row = labels=>({offsetWidth:1,children:labels.map(innerText=>({innerText,colSpan:1}))});
const titles = sign ? ["送货人","运单编号","签收状态","录单件数","已签件数","未签件数"] :
  ["收件人","运单号","回单状态","回单张数"];
if(variant==="duplicate") titles.push(titles[2]);
const header = row(titles);
const scroll=container({".ant-table-header thead tr:first-child":[header],
  ".ant-table-body tbody":[{offsetWidth:1,querySelectorAll:()=>rows}]});
class HTMLTextAreaElement {
  constructor(){this.tagName="TEXTAREA";this.offsetWidth=1;this._v="";}
  get value(){return this._v;}
  set value(s){this._v=s;}
  dispatchEvent(){}
}
const input=new HTMLTextAreaElement();
const search={offsetWidth:1,innerText:"查询",click(){
  clicks++;
  const target=variant==="mixed"?"82000000002":number;
  const values=sign?["不可回显",target,"已签收","3","3","0"]:["不可回显",target,"已返单","1"];
  if(variant==="unknown"){ values[2]="不可回显";values[3]="不可回显"; }
  if(variant==="duplicate")values.push("不可回显");
  rows=[row(values)];
  if(variant==="multiple")rows.push(rows[0]);
  if(variant==="merged")rows[0].children[2].colSpan=2;
}};
const root=container({'textarea[placeholder^="可输入运单号回车换行"]':[input],
  'button[type="button"]':[search],".ant-table-scroll":[scroll]});
const document=container({".g-container":[root]});
const fn=require("node:vm").runInNewContext("("+source+")",{document,location,window,HTMLTextAreaElement,
   Event:class{},setTimeout:cb=>cb()});
fn().then(data=>console.log(JSON.stringify({data,clicks})));
"""


@pytest.mark.parametrize("purpose", ["sign", "receipt"])
@pytest.mark.parametrize("variant", ["ok", "unknown", "duplicate", "mixed", "multiple", "merged"])
def test_visible_non_financial_facts_are_bound_to_one_row(purpose, variant):
    args = _args(purpose)
    source = execute(_TOOL, args)["_form_transfer"]["function"]
    proc = subprocess.run(["node", "-e", _FACTS], text=True, timeout=5, check=True, capture_output=True,
                          input=json.dumps(dict(source=source, purpose=purpose, number=_NUMBER, variant=variant)))
    assert _NUMBER not in proc.stdout and "不可回显" not in proc.stdout
    result = json.loads(proc.stdout)
    assert result["clicks"] == 1
    projected = _parsed(result["data"], args)
    if variant in ("multiple", "mixed"):
        assert projected["status"] == "unverified" and "visible_facts" not in projected
        return
    assert projected["status"] == "row_matched" and projected["complete"] is False
    if variant in ("merged", "duplicate"):
        assert projected["visible_facts"] is None
        return
    facts = projected["visible_facts"]
    if variant == "unknown":
        assert facts["state"] is None and facts["registered" if purpose == "sign" else "sheets"] is None
    elif purpose == "sign":
        assert facts == dict(state="已签收", registered=3, signed=3, unsigned=0)
    else:
        assert facts == dict(state="已返单", sheets=1)
    for bad in ({"state": "不可回显"}, {"extra": "不可回显"},
                {"registered" if purpose == "sign" else "sheets": True}):
        with pytest.raises(ValueError):
            _parsed({**result["data"], "visible_facts": {**facts, **bad}}, args)
