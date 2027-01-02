"""No provider traffic or printers. Exercise the real post-handoff native adapters."""
from pathlib import Path

import pytest

from console.tests.test_manual_saved_print_flow import browser as browser

ADAPTER = (Path(__file__).parents[1] / "static/browser_extensions/ronghui/label-native.js").read_text(encoding="utf-8")
YUNDA = "https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html"
RONGHUI = "https://tms.ronghuiwl.com/module/index"
BEST = "https://v5.800best.com/baseService/others/printSupplement"


@pytest.fixture
def original(browser):
    with browser.new_context() as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_default_timeout(4500)
        context.route("**/*", lambda route: route.abort())

        def start(url, html, setup, platform, kind):
            page.route(url, lambda route: route.fulfill(body=html, content_type="text/html; charset=utf-8"))
            page.goto(url)
            page.evaluate(setup)
            page.add_script_tag(content=ADAPTER)
            page.evaluate("""job => {
              const send = () => dispatchEvent(new CustomEvent('boyi:original-label-native', {detail:job}));
              send(); send();
            }""", {"platform": platform, "kind": kind, "number": "TEST100"})
            return page
        yield start
        assert not errors


@pytest.mark.parametrize("kind", ["child", "receipt"])
@pytest.mark.parametrize("match", [True, False])
def test_yunda_single_order_and_real_row_key(original, kind, match):
    setup = """() => {
      window.jobs = []; window.calls = [];
      window.layui = {layer:{}};
      window.active = {tip: n => jobs.push(['child', n]), returnLabel: id => jobs.push(['receipt', id])};
      window.fetch = async (path, options) => {
        calls.push([path,options.body.get('LogisticsId[]'),options.method]);
        return {ok:true, json: async () => ({total:1,rows:[{Logistics_Id:'NUM',Id:31}]})};
      };
    }""".replace("NUM", "TEST100" if match else "TEST101")
    page = original(YUNDA, "<body></body>", setup, "yunda", kind)
    if not match:
        page.get_by_role("alert").wait_for()
    assert page.evaluate("calls") == [
        ["/ky_inms/public/index.php/business/waybill/batch_print/list.html", "TEST100", "POST"]]
    assert page.evaluate("jobs") == ([[kind, "TEST100" if kind == "child" else 31]] if match else [])


def test_best_only_queries_native_supplement(original):
    html = """<span class="ant-tabs-tab-active">运单补打</span>
    <textarea class="ant-input" placeholder="可输入运单号"></textarea>
    <button id="search">查询</button><button>打印标签</button><button>批量打印子单</button>
    <div class="ant-table-body"><table><tbody></tbody></table></div>"""
    setup = """() => {
      window.clicks = [];
      document.addEventListener("click", e => clicks.push(e.target.textContent));
      document.querySelector('#search').onclick = () => {
        const value = document.querySelector('textarea').value;
        const row = document.querySelector('tbody').insertRow();
        row.className = 'ant-table-row';
        row.insertCell().innerHTML = '<input type="checkbox" checked>';
        row.insertCell().textContent = value;
      };
    }"""
    page = original(BEST, html, setup, "best", "main")
    page.locator("[data-boyi-label-notice]").wait_for()
    assert page.evaluate("clicks") == ["查询"]
    assert page.locator("tbody tr td").last.inner_text() == "TEST100"
    assert "已选中" in page.locator("[data-boyi-label-notice]").inner_text()


@pytest.mark.parametrize("kind", ["child", "receipt"])
@pytest.mark.parametrize("total", [1, 2])
def test_ronghui_exact_match_only_without_entry_or_print(original, kind, total):
    title = "电子标签打印" if kind == "child" else "回单打印"
    html = '<div id="mainMenu"><span class="menu-text">运单管理</span><ul>' + ''.join(
        '<li><a class="menu-title">' + name + '</a></li>' for name in ("运单录入", title)) + '</ul></div>'
    setup = """() => {
      window.actions = [];
      const title = "TITLE", tab = {title}, rows = [{BILL_CODE:"TEST100",R_BILLCODE:'RET'}];
      const q = {value:"",getValue(){return this.value},setValue(n){this.value=n}};
      let loaded, all = false;
      const grid = {getUrl:()=>'/dataQuery/'+(all?'findAll':'findPage')+'ByCallId?id=FIDN_FACE_SINGLE_PRINT'+
        (title==='回单打印'?'_RETURN':''),getData:()=>rows,getTotalCount:()=>TOTAL,getSelecteds:()=>grid.sel||[],
        on:(event,f)=>{loaded=f},un:()=>{},select:r=>{grid.sel=[r]; actions.push(r.BILL_CODE)}};
      const frame = {location:{pathname:'/widget/home',origin:location.origin},mini:{get:k=>({
        datagrid:grid,searchOrderInput:q,CODE_TYPE:{getValue:()=>'BILL_CODE'}
      })[k]},getQueryParam:()=>({BILL_CODE:q.value}),document:{readyState:'complete',getElementById: id =>
        id==='searchBtn'?{textContent:'查询',click(){actions.push('查询'); all=title==='电子标签打印'; loaded()}}:null}};
      window.mini = {get:()=>({getTabs:()=>[],getActiveTab:()=>tab,
        getTabBodyEl:()=>({querySelector:()=>({contentWindow:frame})})})};
      document.addEventListener("click",e=>actions.push(e.target.textContent));
    }""".replace("TITLE", title).replace("TOTAL", str(total))
    page = original(RONGHUI, html, setup, "ronghui", kind)
    page.locator("[data-boyi-label-notice]").wait_for()
    assert page.evaluate("actions") == [title, "查询"] + (["TEST100"] if total == 1 else [])
