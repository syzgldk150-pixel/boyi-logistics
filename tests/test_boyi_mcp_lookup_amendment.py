"""The amendment preview never writes into or clicks an original business control."""

import json
import subprocess

import pytest

from agent.boyi_mcp import ToolProblem
from scripts.boyi_mcp_forms import execute
from tests.test_boyi_mcp_forms_review import _parsed

_NAME = "prepare_waybill_lookup"
_NUMBERS = {"ronghui": "R90000000001", "yunda": "977800001", "best": "82900000001"}
_BEFORE = {"receiver_name": "测试甲", "receiver_phone": "138" + "0" * 8}
_AFTER = {**_BEFORE, "receiver_phone": "139" + "0" * 8}


def _arguments(platform, mode="stage_amendment"):
    return {"mode": mode, "platform": platform, "purpose": "amend", "waybill_no": _NUMBERS[platform],
            "before": _BEFORE, "after": _AFTER}


@pytest.mark.parametrize("params", [
    {"purpose": "print"}, {"purpose": "sign"}, {"mode": "locate"}, {"mode": "save"},
    {"waybill_no": "R900000000010001"}, {"before": {"receiver_name": "模拟人"}},
    {"after": {**_AFTER, "receiver_address": "新地址"}}, {"after": {**_AFTER, "amount": "0"}},
    {"after": {**_AFTER, "receiver_name": "另一位"}}, {"after": _BEFORE},
    {"before": {**_BEFORE, "receiver_name": "某*"}}, {"after": {**_AFTER, "receiver_phone": "138****0000"}},
    {"accept_price": False}, {"do_submit": True},
])
def test_closed_amendment_scope(params):
    with pytest.raises(ToolProblem):
        execute(_NAME, {**_arguments("ronghui"), **params})


_AMEND_JS = r"""
const vm = require("node:vm");
const assert = require("node:assert/strict");
const {scripts, platform, waybill_no:number, before, after} = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const urls = {
  ronghui:["https://tms.ronghuiwl.com","/module/index"],
  best:["https://v5.800best.com","/baseService/alterOrderAndReturnGoods/orderAlter"],
  yunda:["https://kyinms.yunda56.com","/ky_inms/public/index.php/business/waybill/sendwaybill/index.html"],
};
const [origin, pathname] = urls[platform];
const location = {origin, pathname};
let row = {number, ...before}, count=1, rawSearch=number, masked=false, drift=false, display=false, watch, output;
const forbidden = () => { throw new Error("unexpected native interaction"); };
const document = {
  body:{append: e => {display=true;}},
  querySelectorAll: selector => top[selector] || [],
  querySelector: selector => selector===".mini-tab-active" ? {innerText:"运单基础资料修改"} : null,
  createElement(tag) {
    const el = {style:{}, append(){}, isConnected:true, offsetWidth:1, attachShadow:()=>({append(){}}),
      remove(){display=false;this.isConnected=false;}, addEventListener(){}, tagName:tag};
    if (tag==="output") output=el;
    return el;
  }
};
const panel = {offsetWidth:1,get innerText(){return [row.number,row.receiver_name,
  masked ? "不可见" : row.receiver_phone].join("\t")}};
const window = {document, setInterval(f) {watch=f;return 1;},clearInterval(){watch=null;},
  addEventListener(){}, removeEventListener(){}};
window.top = window;
const button = {offsetWidth:1,innerText:"查询",click:forbidden};
const search = {offsetWidth:1,get value(){return rawSearch;},set value(v){forbidden();},dispatchEvent:forbidden};
const top = {};
if (platform === "ronghui") {
  const props = ["BILL_CODE","ACCEPT_MAN","ACCEPT_MAN_PHONE"];
  const datagrid = {el:panel,getColumns:()=>props.map(field=>({field})),
    getData:()=>[{BILL_CODE:row.number,ACCEPT_MAN:row.receiver_name,ACCEPT_MAN_PHONE:row.receiver_phone}],
    getTotalCount:()=>count};
  const searchOrderInput = {el:search, getEnabled:()=>true,getValue:()=>rawSearch,setValue:forbidden};
  top.iframe = [{offsetWidth:1,contentWindow:{location:{origin,pathname:"/widget/home"},
    mini:{get:key=>({datagrid,searchOrderInput})[key]},
    document:{querySelectorAll:s=>s==="#searchBtn.mini-button"?[button]:[]}}}];
} else if (platform==="yunda") {
  top['textarea#textareaBill[name="LogisticsId"]']=[search];
  top["button#send_search_btn"]=[button];
  const grid = {0:panel,length:1,datagrid(action,arg){
    if (action==="getColumnFields") return arg?["Logistics_Id"]:["Buyer_Name","Buyer_Mobile"];
    if (action==="getColumnOption") return {field:arg};
    if (action==="getRows") return [{Logistics_Id:row.number,Buyer_Name:row.receiver_name,Buyer_Mobile:row.receiver_phone}];
    if (action==="getPanel") return [panel];
    if (action==="getData") return {total:count};
    forbidden();
  }};
  window.jQuery = key => key==="#dg" ? grid : null;
} else {
  const label = (textContent, key) => ({textContent,offsetWidth:1,control:{tagName:"INPUT",type:"text",
    offsetWidth:1,readOnly:key==="number",get value(){return masked ? "" : row[key];},set value(v){forbidden();}}});
  const labels = [label("运单号","number"),label("收件人","receiver_name"),label("收件人手机","receiver_phone")];
  top[".g-container"]=[{offsetWidth:1, contains:()=>true,querySelectorAll:selector=>{
    if(selector==='input.J_key-code[placeholder="输入运单号并回车"]') return [search];
    if(selector==="button") return [{offsetWidth:1,innerText:"提交修改",click:forbidden}];
    if(selector==="label") return count===1 ? labels : [...labels,labels[0]];
    return [];
  }}];
}
const env = vm.createContext({window, location, document, setTimeout:cb=>{if(drift)row.number="changed";cb();}});
const run = mode => vm.runInContext("("+scripts[mode]+")()",env,{timeout:1000});
(async()=>{
  const check = await run("check_amendment");
  assert.equal(check.status,"current_matches_before");
  assert.equal(display,false);
  const staged = await run("stage_amendment");
  assert.equal(staged.status,"local_preview");
  assert.equal(staged.submitted,false);
  assert.equal(staged.platform_write,false);
  assert.equal(display,true);
  assert.equal(output.textContent,after.receiver_phone);
  assert.equal(row.receiver_phone,before.receiver_phone);
  assert.equal((await run("stage_amendment")).status,"blocked");
  rawSearch="other";
  watch();
  assert.equal(display,false);
  assert.equal(output.textContent,"");
  assert.equal((await run("stage_amendment")).status,"blocked");
  rawSearch=number;
  count=2;
  assert.equal((await run("check_amendment")).status,"blocked");
  count=1;
  masked=true;
  assert.equal((await run("stage_amendment")).status,"blocked");
  masked=false;
  drift=true;
  assert.equal((await run("stage_amendment")).status,"blocked");
  drift=false;
  row={number,...after};
  const afterResult=await run("check_amendment");
  assert.equal(afterResult.status,"current_matches_after");
  assert.equal((await run("stage_amendment")).status,"current_matches_after");
  assert.equal(display,false);
  process.stdout.write(JSON.stringify({staged,check,afterResult}));
})().catch(err=>{console.error(err.stack);process.exitCode=1;});
"""


@pytest.mark.parametrize("platform", _NUMBERS)
def test_read_and_clear_local_preview_on_ticket_change(platform):
    args = _arguments(platform)
    scripts = {}
    for mode in ("stage_amendment", "check_amendment"):
        response = execute(_NAME, _arguments(platform, mode))
        scripts[mode] = response.pop("_form_transfer")["function"]
        assert not any(v in str(response) for v in (*_BEFORE.values(), _AFTER["receiver_phone"], args["waybill_no"]))
    proc = subprocess.run(["node", "-e", _AMEND_JS], text=True, timeout=10, capture_output=True,
                          input=json.dumps({**args, "scripts": scripts}))
    assert proc.returncode == 0, proc.stderr
    assert not any(v in proc.stdout for v in (*_BEFORE.values(), _AFTER["receiver_phone"], args["waybill_no"]))
    outputs = json.loads(proc.stdout)
    assert _parsed(outputs["staged"], args)["platform_write"] is False
    assert _parsed(outputs["afterResult"], _arguments(platform, "check_amendment"))["status"] == "current_matches_after"
    for forged in ({"submitted": True}, {"platform_write": True}, {"changed_field": "receiver_name"},
                   {"status": "saved"}, {"verified_fields": ["receiver_name"]}):
        with pytest.raises(ValueError):
            _parsed({**outputs["staged"], **forged}, args)
