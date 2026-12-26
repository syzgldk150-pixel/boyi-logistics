"""Local form transfer over the real stdio protocol, with synthetic, isolated platform controls."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agent.boyi_mcp import ToolProblem
from scripts import boyi_mcp_forms as forms

ROOT = Path(__file__).resolve().parents[1]
TOOL = "prepare_form_transfer"
PLATFORMS = ("best", "ronghui", "yunda")
# Entirely fictional values, including the mobile-shaped placeholders.
DRAFT = {
    "sender_name": "测试寄件乙", "sender_phone": "139" + "0" * 8,
    "receiver_name": "模拟收件甲", "receiver_phone": "138" + "0" * 8,
    "receiver_address": "虚构园区甲栋", "goods_name_lines": "样品甲", "quantity_lines": "3",
    "weight_kg": "1.25", "volume_m3": "0.03",
}
CHANGED = {**DRAFT, "receiver_address": "虚构园区乙栋", "goods_name_lines": "样品乙"}


def _arguments(platform, mode):
    args = {"platform": platform, "mode": mode}
    if mode == "fill":
        args["waybill"] = DRAFT
    if mode == "revise":
        args.update(before=DRAFT, waybill=CHANGED)
    return args


@pytest.fixture(scope="module")
def transfers():
    async def run():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "scripts.boyi_mcp_local"], cwd=str(ROOT),
            env={"PYTHONPATH": os.pathsep.join([str(ROOT / "agent"), str(ROOT), os.getenv("PYTHONPATH", "")])},
        )
        scripts = {}
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {item.name: item for item in (await session.list_tools()).tools}
            assert tools[TOOL].inputSchema["additionalProperties"] is False
            for platform in PLATFORMS:
                scripts[platform] = {}
                for mode in ("inspect", "fill", "revise"):
                    start = int(time.time())
                    response = await session.call_tool(TOOL, _arguments(platform, mode))
                    assert not response.isError
                    data = response.structuredContent
                    assert data["status"] == "prepared" and data["executed"] is False
                    assert data["platform"] == platform and data["mode"] == mode
                    assert (start + 300) * 1000 <= data["expires_ms"] <= (int(time.time()) + 300) * 1000
                    assert set(data["fields"]) == (set() if mode == "inspect" else set(DRAFT))
                    assert json.loads(response.content[0].text) == data
                    visible = response.model_dump_json(by_alias=True, exclude={"meta"})
                    for value in (DRAFT["receiver_name"], DRAFT["receiver_phone"], DRAFT["sender_name"],
                                  DRAFT["receiver_address"], CHANGED["receiver_address"], "_form_transfer",
                                  "async () =>"):
                        assert value not in visible
                    assert set(response.meta) == {"boyiForm"} and set(response.meta["boyiForm"]) == {"function"}
                    scripts[platform][mode] = response.meta["boyiForm"]["function"]
                # Valid requests can still be stale or address a different draft.
                subset = ("receiver_phone", "receiver_name", "receiver_address")
                fill_subset = await session.call_tool(TOOL, {
                    "platform": platform, "mode": "fill", "waybill": {k: DRAFT[k] for k in subset},
                })
                assert not fill_subset.isError
                scripts[platform]["fill_subset"] = fill_subset.meta["boyiForm"]["function"]
                for alias, before, after in [
                    ("stale", {**DRAFT, "weight_kg": "2.25"}, CHANGED),
                    ("subset", {k: DRAFT[k] for k in subset}, {k: CHANGED[k] for k in subset}),
                    ("reverse", CHANGED, DRAFT),
                ]:
                    revised = await session.call_tool(TOOL, {
                        "platform": platform, "mode": "revise", "before": before, "waybill": after,
                    })
                    assert not revised.isError
                    scripts[platform][alias] = revised.meta["boyiForm"]["function"]
            contact = {k: DRAFT[k] for k in ("receiver_name", "receiver_phone")}
            amendment = {"platform": "ronghui", "purpose": "amend", "waybill_no": "R90000000001",
                         "before": contact, "after": {**contact, "receiver_phone": DRAFT["sender_phone"]}}
            for name, arguments in [
                (TOOL, {"mode": "review", "platform": "best", "waybill": {**DRAFT, "route": "模拟路由"}}),
                ("prepare_waybill_lookup", {**amendment, "mode": "stage_amendment"}),
                ("prepare_waybill_lookup", {**amendment, "mode": "check_amendment"}),
            ]:
                transfer = await session.call_tool(name, arguments)
                assert not transfer.isError and transfer.structuredContent["executed"] is False
                assert transfer.meta["boyiForm"]["function"].startswith("async () =>")
                public = transfer.model_dump_json(by_alias=True, exclude={"meta"})
                assert all(value not in public for value in (*contact.values(), DRAFT["sender_phone"],
                                                              "模拟路由", amendment["waybill_no"], "async () =>"))
            for invalid in [
                {"mode": "save"}, {"mode": "fill", "waybill": {**DRAFT, "price": "7"}},
                {"mode": "fill", "waybill": {**DRAFT, "receiver_address": "<script>模拟文字</script>"}},
                {"mode": "revise", "before": DRAFT, "waybill": {**DRAFT, "receiver_name": "另一位虚构收件人"}},
            ]:
                rejected = await session.call_tool(TOOL, {"platform": "best", **invalid})
                assert rejected.isError and not rejected.meta
                assert rejected.structuredContent["executed"] is False
                assert DRAFT["receiver_phone"] not in rejected.model_dump_json()
                assert "模拟文字" not in rejected.model_dump_json()
        return scripts
    return asyncio.run(run())


def test_stdio_transfer_only_in_private_metadata(transfers):
    assert set(transfers) == set(PLATFORMS)


@pytest.mark.parametrize("bad", [
    {"platform": "other"}, {"url": "https://example.invalid"}, {"selector": "#other"},
    {"confirm": True}, {"action": "submit"}, {"mode": "inspect"}, {"before": DRAFT},
    {"waybill": {}}, {"waybill": {**DRAFT, "sender_name": "甲\n乙"}},
    {"waybill": {**DRAFT, "receiver_phone": "555-0000"}}, {"waybill": {**DRAFT, "quantity_lines": "0"}},
    {"waybill": {**DRAFT, "weight_kg": "-1"}}, {"waybill": {**DRAFT, "volume_m3": "NaN"}},
    {"waybill": {**DRAFT, "goods_name_lines": "甲\n乙", "quantity_lines": "1\n2"}},
    {"mode": "revise"}, {"mode": "revise", "before": DRAFT},
    {"mode": "revise", "before": {**DRAFT, "receiver_phone": DRAFT["sender_phone"]}},
    {"mode": "revise", "before": {key: value for key, value in DRAFT.items() if key != "sender_phone"}},
    *({"waybill": {**DRAFT, name: "1"}} for name in (
        "amount", "payment", "cod", "fee", "price", "Freight", "LogisticsId", "BILL_CODE",
        "waybill_no", "agent_id", "javascript", "receipt_required", "is_confirmed",
    )),
])
def test_closed_form_contract(bad):
    with pytest.raises(ToolProblem):
        forms.execute(TOOL, {**_arguments("best", "fill"), **bad})


# Only modeled form controls are available. No browser, network, real account, clock wait or platform code.
_FORM_SETUP = r"""
const vm = require("node:vm");
const assert = require("node:assert/strict");
const {platform, scripts, draft, changed} = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const origins = {
  best: ["https://v5.800best.com", "/baseService/transOrder/networkProductOrder"],
  ronghui: ["https://tms.ronghuiwl.com", "/module/index"],
  yunda: ["https://kyinms.yunda56.com", "/ky_inms/public/index.php/business/waybill/entry/indexNew.html"],
};
const fields = {
  sender_name: ["sendPerson", "SEND_MAN", "SenderName"],
  sender_phone: ["sendPhone", "SEND_MAN_PHONE", "SenderMobile"],
  receiver_name: ["acceptPersonDetail", "ACCEPT_MAN", "BuyerName"],
  receiver_phone: ["acceptPhone", "ACCEPT_MAN_PHONE", "BuyerMobile"],
  receiver_address: ["acceptAddressDetail", "ACCEPT_MAN_ADDRESS", "BuyerAddress"],
  goods_name_lines: ["goods", "GOODS_NAME", "ItemName"],
  quantity_lines: ["amount", "PIECE_NUMBER", "Piece"],
  weight_kg: ["actualWeight", "BILL_WEIGHT", "GrossWeight"],
  volume_m3: ["cubic", "VOLUME", "Volume"],
};
function form() {
  const [origin, pathname] = origins[platform];
  const location = {origin, pathname};
  const controls = {}, selectors = {}, mini = {}, writes = [];
  const root = {querySelectorAll: key => selectors[key] || []};
  const window = {location, document: root};
  window.top = window;
  const env = {
    window, location, document: root, Date: {now: () => Date.now()},
    setTimeout: cb => cb(),
  };
  class Field {
    constructor(key) {
      this.key = key;
      this.raw = "";
      this.offsetWidth = 10;
      this.type = "text";
      this.ownerDocument = {defaultView: window};
    }
    get value() { return this.raw; }
    set value(v) {
      this.raw = v;
      writes.push(this.key);
      if (env.mutate) env.mutate(this);
    }
    dispatchEvent(event) { assert.equal(event.type, "input"); assert.equal(event.bubbles, true); }
  }
  window.HTMLInputElement = Field;
  window.Event = class { constructor(type, opts) {this.type = type; this.bubbles = opts.bubbles;} };
  const no = new Field("number");
  if (platform === "best") {
    const panel = {offsetWidth: 10, querySelectorAll: root.querySelectorAll};
    selectors['[role="tab"][aria-selected="true"]'] = [{offsetWidth: 10, textContent: "运单录入"}];
    selectors['[role="tabpanel"][aria-hidden="false"]'] = [panel];
    selectors["#code"] = [no];
  } else if (platform === "ronghui") {
    mini.BILL_CODE = {getValue: () => no.value};
    mini.SEND_SITE_CODE = {};
    const contentWindow = {
      location: {origin, pathname: "/widget/home"}, mini: {get: key => mini[key]},
      document: {getElementById: id => selectors[id]?.[0]},
    };
    selectors["iframe"] = [{offsetWidth: 10, contentWindow}];
    selectors[".mini-tab-active"] = [{innerText: "运单录入"}];
  } else {
    selectors['input[name="LogisticsId"]'] = [no];
    window.jQuery = element => ({combogrid(action, text) {
      if (action === "textbox") return [element];
      if (action === "getText") return element.value;
      if (action === "getValue") return element.rawId ?? element.value;
      if (action === "setText") {element.value = text; return;}
      if (action === "setValue") {element.rawId = text; return;}
      throw new Error("unexpected combo operation");
    }});
    window.jQuery.fn = {combogrid: true};
  }
  for (const [key, [best, rh, yd]] of Object.entries(fields)) {
    const f = controls[key] = new Field(key);
    if (platform === "best") {
      selectors["#" + best] = selectors["input#" + best] = [f];
      if (best === "goods") selectors[".ant-form-item"] = [{
        querySelector: s => s === "label" ? {textContent: "货物名称"} : null,
        querySelectorAll: s => s === 'input[type="text"]' ? [f] : [],
      }];
    } else if (platform === "ronghui") {
      selectors[rh + "$text"] = [f];
      mini[rh] = {type: "textbox", getValue: () => f.value, setValue: v => {f.value = v;}};
    } else if (["BuyerName", "BuyerMobile", "SenderMobile", "SenderName"].includes(yd)) {
      selectors['input[textboxname="' + yd + '"].combogrid-f'] = [f];
    } else {
      selectors['input[name="' + yd + '"]'] = [f];
    }
  }
  const context = vm.createContext(env, {codeGeneration: {strings: false, wasm: false}});
  const run = async mode => {
    const r = await vm.runInContext("(" + scripts[mode] + ")()", context, {timeout: 1000});
    assert.equal(r.submitted, false);
    for (const v of [draft.receiver_phone, draft.receiver_name, draft.receiver_address, changed.receiver_address]) {
      assert(!JSON.stringify(r).includes(v));
    }
    return r;
  };
  return {run, env, controls, writes, no, selectors};
}

"""

_NODE = _FORM_SETUP + r"""
(async () => {
  const page = form();
  const inspected = await page.run("inspect");
  assert.equal(inspected.status, "inspected");
  assert.equal(inspected.available.length, 9);
  assert.equal(page.writes.length, 0);
  const fill = await page.run("fill");
  assert.equal(fill.status, "human_required");
  assert.deepEqual([...fill.written].sort(), Object.keys(draft).sort());
  for (const key of Object.keys(draft)) assert.equal(page.controls[key].value, draft[key]);
  const populated = page.writes.length;
  for (const alias of ["stale", "subset"]) {
    assert.equal((await page.run(alias)).status, "blocked");
    assert.equal(page.writes.length, populated);
  }
  const revised = await page.run("revise");
  assert.equal(revised.status, "human_required");
  assert.deepEqual([...revised.written].sort(), ["goods_name_lines", "receiver_address"]);
  for (const key of Object.keys(changed)) assert.equal(page.controls[key].value, changed[key]);
  const count = page.writes.length;
  assert.equal((await page.run("revise")).status, "blocked");
  assert.equal(page.writes.length, count);
  assert.equal((await page.run("reverse")).status, "human_required");
  for (const key of Object.keys(draft)) assert.equal(page.controls[key].value, draft[key]);

  const blocked = async (setup, mode = "fill") => {
    const p = form();
    setup(p);
    const result = await p.run(mode);
    assert.equal(result.status, "blocked");
    assert.equal(result.retry_allowed, false);
    assert.equal(p.writes.length, 0);
  };
  await blocked(p => p.env.location.origin = "https://example.invalid");
  await blocked(p => p.env.location.pathname = "/other");
  await blocked(p => p.env.window.top = {});
  await blocked(p => p.env.Date.now = () => Number.MAX_SAFE_INTEGER);
  await blocked(p => p.controls.receiver_name.raw = "已有其他草稿");
  await blocked(p => p.controls.receiver_phone.readOnly = true);
  await blocked(p => p.controls.goods_name_lines.offsetWidth = 0);
  await blocked(p => p.controls.weight_kg.disabled = true);
  await blocked(p => {
    for (const key of Object.keys(draft)) p.controls[key].raw = draft[key];
  }, "revise");
  await blocked(p => p.no.raw = "SYNTHETIC");
  if (platform === "ronghui") {
    function allocated(p, rows, status=200) {
      p.no.raw = "R90000000001";
      const w = p.selectors.iframe[0].contentWindow;
      w.mini.get("BILL_CODE").getReadOnly = () => true;
      w.performance = {getEntriesByType: () => [{
        name:w.location.origin + "/dataQuery/findAllByCallId?id=FIND_TMS_BILL_CODE_BY",responseStatus:200,
      }]};
      w.AbortSignal = AbortSignal;
      w.URLSearchParams = URLSearchParams;
      w.fetch = async (url, opts) => {
        assert.equal(url,"/dataQuery/findAllByCallId?id=GET_BILL_BY_BILLCODE");
        assert.equal(opts.redirect,"error");
        assert.equal(opts.body.toString(),"BILL_CODE=" + p.no.raw);
        return {status, headers:{get:()=>"application/json"}, json: async () => rows};
      };
    }
    await blocked(p => allocated(p, [{}]));
    await blocked(p => allocated(p, {total:0}));
    await blocked(p => allocated(p, [], 503));
    const fresh = form();
    allocated(fresh, []);
    assert.equal((await fresh.run("fill")).status, "human_required");
    await blocked(p => p.selectors["iframe"].push(p.selectors["iframe"][0]));
    await blocked(p => p.selectors[".mini-tab-active"][0].innerText = "运单基础资料修改");
  }
  if (platform === "best") {
    await blocked(p => p.selectors["input#acceptPhone"].push(p.controls.receiver_phone));
  }
  if (platform === "yunda") {
    await blocked(p => p.controls.receiver_name.rawId = "other");
  }

  await blocked(p => p.controls.sender_name.raw = "另一个草稿", "fill_subset");
  const sub = form();
  assert.equal((await sub.run("fill_subset")).status, "human_required");
  sub.controls.sender_name.raw = "随后改动了其他字段";
  assert.equal((await sub.run("subset")).status, "blocked");
  assert.equal(sub.writes.length, 3);

  const drift = form();
  await drift.run("fill");
  const prior = drift.writes.length;
  drift.controls.goods_name_lines.raw = "已手工编辑";
  assert.equal((await drift.run("revise")).status, "blocked");
  assert.equal(drift.writes.length, prior);

  drift.controls.goods_name_lines.raw = draft.goods_name_lines;
  drift.no.raw = "SYNTHETIC";
  assert.equal((await drift.run("revise")).status, "blocked");
  assert.equal(drift.writes.length, prior);

  const partial = form();
  partial.env.mutate = () => {partial.no.raw = "CHANGED";};
  const moved = await partial.run("fill");
  assert.equal(moved.status, "partial_check_manually");
  assert.equal(moved.retry_allowed, false);
  assert.equal(partial.writes.length, 1);

  const expired = form();
  expired.env.mutate = () => {expired.env.Date.now = () => Number.MAX_SAFE_INTEGER;};
  assert.equal((await expired.run("fill")).status, "partial_check_manually");
  assert.equal(expired.writes.length, 1);

  const reset = form();
  reset.env.setTimeout = cb => {reset.controls.receiver_address.raw = ""; cb();};
  const missing = await reset.run("fill");
  assert.equal(missing.status, "partial_check_manually");
  assert.equal(missing.reason, "readback_mismatch");
})().catch(err => {console.error(err.message); process.exitCode = 1;});
"""


@pytest.mark.parametrize("platform", PLATFORMS)
def test_generated_transfer_with_mock_platform_controls(transfers, platform):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the isolated script checks")
    run = subprocess.run(
        [node, "-e", _NODE], input=json.dumps({
            "scripts": transfers[platform], "platform": platform, "draft": DRAFT, "changed": CHANGED,
        }), capture_output=True, text=True, timeout=15,
    )
    assert run.returncode == 0, run.stderr
