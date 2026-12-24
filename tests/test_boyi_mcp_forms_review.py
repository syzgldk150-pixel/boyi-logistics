"""Original page review in the existing offline form model. No browser or real prices."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from agent.boyi_mcp import ToolProblem
from scripts.boyi_mcp_client import _result
from scripts.boyi_mcp_forms import execute
from tests.test_boyi_mcp_forms import CHANGED, DRAFT, PLATFORMS, TOOL, _FORM_SETUP

_FACTS = {"destination_site": "示例网点", "route": "模拟路线甲"}
_BEST = {"warehouse_line": "模拟仓线", "address_region": "示例区", "address_town": "示例镇"}


def _arguments(platform):
    extras = _BEST if platform == "best" else {}
    return {"platform": platform, "mode": "review", "waybill": {**DRAFT, **_FACTS, **extras}}


_REVIEW_JS = _FORM_SETUP + r"""
(async () => {
  const p = form();
  assert.equal((await p.run("fill")).status, "human_required");
  const initial = p.writes.length;
  const first = p.selectors.iframe?.[0]?.contentWindow.document || p.env.document;
  const controls = [];
  const label = (textContent, value) => {
    const control = {tagName:"INPUT", type:"text", offsetWidth:1, readOnly:true, value};
    controls.push({textContent, control, offsetWidth:1});
    return control;
  };
  const route = label("计划路由", "模拟路线甲");
  const quote = label("系统报价", "￥0.00");
  label("客户运费", "200");
  label("目的分拨", "无关分拨");
  if (platform !== "best") label("目的网点", "示例网点");
  const combo = text => {
    const rendered = {offsetWidth:1, innerText:text, querySelectorAll:()=>[]};
    return {offsetWidth:1, getAttribute:()=>null, querySelectorAll:s=>
      s===".ant-select-selection__rendered" ? [rendered] : []};
  };
  if (platform === "best") {
    p.selectors['div#dispSiteId.ant-select'] = [combo("示例网点"), {offsetWidth:0}];
    p.selectors['div#fillingWarehouseLine.ant-select'] = [combo("模拟仓线")];
    p.selectors['div#acceptCanton input.ant-select-search__field'] = [{offsetWidth:1, value:"示例区"}];
    p.selectors['input#townName'] = [{offsetWidth:1, value:"示例镇"}];
  }
  p.selectors.label = controls;
  const roots = [first, ...(p.selectors['[role="tabpanel"][aria-hidden="false"]'] || [])];
  for (const el of roots) {
    el.contains = control => controls.some(c => c.control === control);
    el.querySelectorAll = key => p.selectors[key] || [];
  }
  const ok = await p.run("review");
  assert.equal(ok.status,"reviewed");
  assert.equal(ok.displayed_quote,"0.00");
  assert.equal(ok.quote_accepted,false);
  assert.equal(ok.checks.destination_site,"matched");
  assert.equal(ok.checks.route,"matched");
  if (platform === "best") {
    assert.equal(ok.checks.warehouse_line,"matched");
    assert.equal(ok.checks.address_town,"matched");
    assert.equal(ok.checks.address_region,"matched");
  }
  quote.readOnly = false;
  assert.equal((await p.run("review")).displayed_quote,null);
  quote.readOnly = true;
  quote.value = "待计算";
  assert.equal((await p.run("review")).displayed_quote,null);
  quote.value = "38.01";
  label("系统报价", "38.01");
  assert.equal((await p.run("review")).displayed_quote,null);
  controls.pop();
  route.value = "不同路线";
  const mismatch = await p.run("review");
  assert.equal(mismatch.checks.route,"mismatch");
  assert.equal(mismatch.displayed_quote,null);
  route.value = "";
  assert.equal((await p.run("review")).checks.route,"unavailable");
  p.env.setTimeout = cb => {quote.value = "42.03"; cb();};
  assert.equal((await p.run("review")).reason,"review_changed");
  p.controls.receiver_phone.raw = "不匹配";
  assert.equal((await p.run("review")).reason,"draft_mismatch");
  assert.equal(p.writes.length,initial);
  process.stdout.write(JSON.stringify(ok));
})().catch(err => { console.error(err.stack); process.exitCode = 1; });
"""


def _parsed(data, args):
    fence = chr(96) * 3
    body = SimpleNamespace(text=fence + "json" + json.dumps(data) + fence)
    return _result(SimpleNamespace(isError=False, content=[body]), args)


@pytest.mark.parametrize("platform", PLATFORMS)
def test_stable_review_is_read_only_and_does_not_leak_inputs(platform):
    args = _arguments(platform)
    scripts = {}
    for request in [args, {"mode": "fill", "platform": platform, "waybill": DRAFT}]:
        response = execute(TOOL, request)
        scripts[request["mode"]] = response.pop("_form_transfer")["function"]
        assert not any(value in str(response) for value in (*_FACTS.values(), DRAFT["receiver_name"]))
    run = subprocess.run(["node", "-e", _REVIEW_JS], input=json.dumps({
        "scripts": scripts, "platform": platform, "draft": DRAFT, "changed": CHANGED,
    }), capture_output=True, text=True, timeout=10)
    assert run.returncode == 0, run.stderr
    reviewed = json.loads(run.stdout)
    assert _parsed(reviewed, args)["displayed_quote"] == "0.00"
    for forged in ({"displayed_quote": "99999999999"}, {"displayed_quote": 0}, {"quote_accepted": True},
                   {"checks": {}}, {"verified_fields": []}, {"platform": "other"}):
        with pytest.raises(ValueError):
            _parsed({**reviewed, **forged}, args)


@pytest.mark.parametrize("override", [
    {"mode": "fill"}, {"before": DRAFT}, {"waybill": {**DRAFT, "route": "占位\n第二行"}},
    {"waybill": {**DRAFT, "price": "3"}}, {"waybill": {**DRAFT, "receiver_address": ""}},
    {"waybill": {k: v for k, v in DRAFT.items() if k != "receiver_address"}},
])
def test_review_facts_cannot_be_used_as_writable_inputs(override):
    with pytest.raises(ToolProblem):
        execute(TOOL, {**_arguments("yunda"), **override})
