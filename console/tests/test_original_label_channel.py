"""The MV3 label bridge opens a fresh original page and hands off once, without printing."""

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from console.services.browser_extension_package import EXTENSION_ROOT, PACKAGE_FILES, build_ronghui_extension_package

BOYI = "https://boyi.homes"
ROUTE = BOYI + "/electronic-labels"
FRAME = BOYI + "/ocr/boyi/frame"
YUNDA = "https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html?page=tab&p=nil"
RONGHUI = "https://tms.ronghuiwl.com/module/index?mv=index"
BEST = "https://v5.800best.com/baseService/others/printSupplement"
PAGES = {
    YUNDA: '<input name="LogisticsId">',
    RONGHUI: '<div id="mainTabs"></div><nav id="mainMenu"><a class="menu-title">运单</a></nav>',
    BEST: '<div class="ant-tabs-tab-active">运单补打</div><textarea class="ant-input" placeholder="可输入运单号"></textarea>'
          '<button>查 询</button><button>批量打印子单</button><button>打印标签</button>',
}
HOST = """<button type="button">打开</button><script>
window.messages = [];
window.job = {type:'boyi:original-label', requestId:crypto.randomUUID(), platform:'yunda', kind:'child', number:'TEST-41'};
document.querySelector('button').onclick = () => window.postMessage(job, location.origin);
window.addEventListener('message', e => {
  if (e.origin === location.origin && e.data?.type === 'boyi:original-label-result') messages.push(e.data);
});
</script>"""


def test_reviewed_label_scripts_use_original_hosts_and_no_extra_permissions():
    manifest = json.loads((EXTENSION_ROOT / "manifest.json").read_text())
    assert manifest["version"] == "0.4.14"
    assert set(manifest["permissions"]) == {"declarativeNetRequestWithHostAccess", "cookies", "webRequest", "storage"}
    assert set(manifest["host_permissions"]) == {
        BOYI + "/*", "https://100.107.181.3:8443/*", "https://tms.ronghuiwl.com/*", "http://tms.ronghuiwl.com/*",
        "https://v5.800best.com/*", "http://v5.800best.com/*",
    }
    assert "externally_connectable" not in manifest
    for name in ("label-receiver.js", "label-native.js"):
        script, = [s for s in manifest["content_scripts"] if name in s.get("js", [])]
        assert not script.get("all_frames") and script["run_at"] == "document_start"
        assert set(script["matches"]) == {url.partition("?")[0] + "*" for url in PAGES}
        assert script.get("world", "ISOLATED") == ("MAIN" if name == "label-native.js" else "ISOLATED")
    assert {"label-host.js", "label-receiver.js", "label-native.js"} <= set(PACKAGE_FILES)


@pytest.fixture
def bridge(tmp_path, request):
    # Install the actual ZIP. Most tests replace only the native UI adapter with an event probe.
    pw = pytest.importorskip("playwright.sync_api")
    ext = tmp_path / "extension"
    ext.mkdir()
    with ZipFile(BytesIO(build_ronghui_extension_package()[0])) as archive:
        for name in PACKAGE_FILES:
            (ext / name).write_bytes(archive.read(f"extension/{name}"))
    if not getattr(request, "param", False):
        (ext / "label-native.js").write_text("""
          window.received = [];
          window.addEventListener('boyi:original-label-native', e => window.received.push(e.detail));
        """)
    with pw.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for the original label channel")
        context = playwright.chromium.launch_persistent_context(
            tmp_path / "profile", channel="chromium", headless=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=127.0.0.1:9",
                  f"--disable-extensions-except={ext}", f"--load-extension={ext}"],
        )
        context.set_default_timeout(5000)
        pages = {**PAGES, ROUTE: HOST, FRAME: HOST, BOYI + "/": HOST, BOYI + "/ocr": f'<iframe src="{FRAME}"></iframe>'}

        def serve(route):
            body = pages.get(route.request.url)
            if body is None:
                route.abort()
            else:
                route.fulfill(content_type="text/html; charset=utf-8", body="<!doctype html>" + body)

        context.route("**/*", serve)
        try:
            page = context.new_page()
            page.goto(ROUTE)
            yield context, page, pages
        finally:
            context.close()


def _open(context, page, **extra):
    page.evaluate("extra => Object.assign(job, extra)", extra)
    with context.expect_page() as opened:
        page.get_by_role("button", name="打开").click()
    page.wait_for_function("messages.some(x => x.requestId === job.requestId && x.ok)")
    assert page.evaluate("Object.keys(messages.at(-1)).sort()") == ["message", "ok", "requestId", "type"]
    target = opened.value
    target.wait_for_function("location.href !== 'about:blank'")
    target.wait_for_load_state()
    assert target.evaluate("window.opener === null")
    return target


@pytest.mark.parametrize("platform,kind,url", [
    ("yunda", "child", YUNDA), ("ronghui", "receipt", RONGHUI), ("best", "main", BEST),
])
def test_only_the_opened_top_level_document_receives_the_job_once(bridge, platform, kind, url):
    context, page, _ = bridge
    target = _open(context, page, platform=platform, kind=kind)
    assert target.url == url
    target.wait_for_function("received.length === 1")
    assert target.evaluate("received") == [{"platform": platform, "kind": kind, "number": "TEST-41"}]
    target.reload()
    assert target.evaluate("received") == []
    page.bring_to_front()
    page.get_by_role("button").click()
    page.wait_for_function("messages.length === 2")
    assert not page.evaluate("messages[1].ok")


def test_native_login_does_not_resume_previous_action(bridge):
    context, page, pages = bridge
    login = "https://ky-sso.yunda56.com/login"
    pages[YUNDA] = f'<script>location.replace("{login}")</script>'
    pages[login] = '<input type="password">'
    target = _open(context, page)
    target.wait_for_url(login)
    pages[YUNDA] = PAGES[YUNDA]
    target.goto(YUNDA)
    assert target.evaluate("received") == []


def test_same_origin_entry_frame_and_spa_route_are_supported(bridge):
    context, page, _ = bridge
    page.goto(BOYI + "/ocr")
    frame = page.frames[1]
    target = _open(context, frame, platform="ronghui", kind="child")
    target.wait_for_function("received.length === 1")
    assert target.url == RONGHUI
    page.bring_to_front()
    page.goto(BOYI + "/")
    page.evaluate("history.pushState(null, '', '/electronic-labels')")
    target = _open(context, page, platform="yunda", kind="receipt")
    target.wait_for_function("received.length === 1")
    assert target.url == YUNDA


def test_invalid_or_unprompted_actions_do_not_open_tabs(bridge):
    context, page, pages = bridge
    initial = len(context.pages)
    pages[ROUTE] = HOST + "<script>window.postMessage(job, location.origin)</script>"
    page.reload()
    page.wait_for_function("messages.length === 1")
    assert not page.evaluate("messages[0].ok")
    for index, change in enumerate([
        {"number": "TEST&extra"}, {"platform": "best", "kind": "child"}, {"platform": "not-a-carrier"},
        {"platform": "ronghui", "kind": "main"}, {"url": "https://other.example/"},
    ], 2):
        page.evaluate("change => Object.assign(job, {number:'TEST-41', platform:'yunda',kind:'child'}, change)", change)
        page.get_by_role("button").click()
        page.wait_for_function("n => messages.length === n", arg=index)
        assert not page.evaluate("messages.at(-1).ok")
    assert len(context.pages) == initial


@pytest.mark.parametrize("bridge", [True], indirect=True)
def test_packaged_channel_opens_native_child_picker_from_console_script(bridge):
    context, page, pages = bridge
    pages[YUNDA] = PAGES[YUNDA] + """<script>
      window.jobs = [];
      window.layui = {layer:{}};
      window.active = {tip:number => jobs.push(['child', number])};
      window.fetch = async (path, {body}) => {
        if (!path.endsWith('/batch_print/list.html') || body.get('LogisticsId[]') !== 'TEST-41') throw Error();
        return {ok:true, json:async () => ({total:1, rows:[{Id:31, Logistics_Id:'TEST-41'}]})};
      };
    </script>"""
    page.add_script_tag(content=(EXTENSION_ROOT.parents[1] / "js/platform_label_print.js").read_text())
    page.route("**/electronic-labels/lookup?number=TEST-41", lambda route: route.fulfill(json={
        "ok": True, "can_print": True, "waybill": None, "original": {
            "query_number": "TEST-41", "number": "TEST-41", "platforms": ["ronghui", "yunda", "best"]}}))
    page.evaluate("""() => {
      Object.assign(job, {queryNumber:'TEST-41', originalOnly:true, chooseSite:true});
      document.querySelector('button').onclick = () => BoyiPlatformLabel.openOriginal(job, msg => window.report = msg);
    }""")
    with context.expect_page() as opened:
        page.get_by_role("button", name="打开").click()
    target = opened.value
    target.wait_for_function("window.jobs?.length === 1")
    assert target.url == YUNDA
    assert target.evaluate("jobs") == [["child", "TEST-41"]]
    page.wait_for_function("window.report?.includes('登录')")
    target.reload()
    assert target.evaluate("jobs") == []
