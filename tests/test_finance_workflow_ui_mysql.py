"""Exercise the actual finance template, HTTP routes and migrated database without production services."""

from io import BytesIO
import os
from pathlib import Path
import threading
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from shared.finance import FinanceRepository
from tests.test_finance_books_mysql import new, save, first, ADMIN
from tests.test_finance_gl_mysql import database, require_loopback, voucher  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")
MONTH = "2026-02"


def png(name, color):
    from PIL import Image

    stream = BytesIO()
    Image.new("RGB", (60, 40), color).save(stream, "PNG")
    return {"name": name + ".png", "mimeType": "image/png", "buffer": stream.getvalue()}


def shot(page, name):
    if folder := os.getenv("BOYI_BOOK_SHOTS"):
        page.screenshot(animations="disabled", path=Path(folder) / (name + ".png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")


@pytest.fixture()
def workbench(database, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    from console import line_camera
    from console.app import ConsoleHTTPServer, LocalDocFlowApp
    from console.routes import finance
    from console.services import finance_documents, finance_scans
    from console.tests.test_finance_close_browser import _render
    from console.tests.test_finance_vouchers_browser import CONSOLE_DIR

    repo = new(database)
    html = _render()
    invites, errors, requests = [], [], []
    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app._finance_ledger_repository = FinanceRepository(database._connection)
    app.routes = finance

    class Store:
        blobs = {}

        def put_if_absent(self, key, raw):
            self.blobs.setdefault(key, raw)

        def read(self, key):
            return self.blobs[key]

    class Pairing(line_camera.CameraBroker):
        def signal(self, body, *, owner=""):
            result = super().signal(body, owner=owner)
            if body.get("op") == "create":
                invites.append(result["pair"] + "." + result["invite"])
            return result

    def authenticate(handler):
        user = {
            "id": 7,
            "role": "super_admin",
            "username": "local-finance-test",
            "access_permissions": ["finance:view", "finance:operate"],
        }
        app._set_current_admin_user(handler, user)
        return user

    app._authenticated_user_from_request = authenticate
    app._mysql_console_principal = lambda user: {"id": user["id"]}
    monkeypatch.setattr(finance_documents, "archive_store", lambda *, finance: Store())
    monkeypatch.setattr(finance_scans, "archive_store", lambda *, finance: Store())
    pairing = Pairing()
    monkeypatch.setattr(line_camera, "broker", pairing)
    with ConsoleHTTPServer(("127.0.0.1", 0), app._build_handler()) as server, playwright.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium required for the finance workflow browser test")
        base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def routes(route):
            req = route.request
            path = urlsplit(req.url).path
            if not req.url.startswith(base + "/"):
                return route.abort()
            if path.startswith("/static/"):
                resource = CONSOLE_DIR / path[1:]
                return route.fulfill(path=str(resource)) if resource.is_file() else route.fulfill(status=404)
            if path.startswith("/modules/finance"):
                return route.fulfill(content_type="text/html", body=html)
            if path == "/line-camera":
                return route.fulfill(
                    content_type="text/html",
                    body=(CONSOLE_DIR / "templates/line_camera.html").read_text(encoding="utf-8"),
                )
            if path == "/line-camera/signal":
                try:
                    return route.fulfill(json=dict(pairing.signal(req.post_data_json), ok=True))
                except line_camera.CameraError:
                    return route.fulfill(status=400, json={"ok": False, "message": "配对已结束"})
            if path.startswith("/finance/"):
                requests.append((req.method, path))
                return route.continue_()
            return route.fulfill(status=404)

        try:
            with pw.chromium.launch(
                args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]
            ) as browser:
                with browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["camera"]) as ctx:
                    ctx.route("**/*", routes)
                    page = ctx.new_page()
                    page.set_default_timeout(8000)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on(
                        "response",
                        lambda r: (
                            errors.append(str(r.status) + " " + urlsplit(r.url).path)
                            if r.status >= 400 and "/finance/" in r.url
                            else None
                        ),
                    )

                    def visit(path=""):
                        page.goto(f"{base}/modules/finance{path}?period={MONTH}&book_id={repo.book_id}")
                        page.locator("[data-book-select]").wait_for()

                    yield SimpleNamespace(
                        repo=repo,
                        page=page,
                        ctx=ctx,
                        app=app,
                        invites=invites,
                        visit=visit,
                        requests=requests,
                        errors=errors,
                        base=base,
                    )
                    assert not errors
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_handwritten_settlement_preview_and_posting(workbench):
    w = workbench
    page = w.page

    def read(method, path, **kwargs):
        assert path.endswith("/finance-paper-read")
        params = kwargs["payload"]["params"]
        if not params:
            return {"ok": True, "data": {"engines": [{"engine": "qwen", "model": "测试引擎", "configured": True}]}}
        assert params["engine"] == "qwen" and params["image"]
        return {
            "ok": True,
            "data": {
                "fields": {"sender_name": "测试寄件", "receiver_name": "测试收件"},
                "freight_candidate": "100",
                "model": "测试引擎",
                "needs_review": True,
                "number_candidate": uuid4().hex[:12],
            },
        }

    w.app._agent_request = read
    w.visit("/orders")
    page.get_by_text("扫描手写单", exact=True).click()
    scan = page.locator("dialog.fs-desk")
    scan.locator('input[type="file"]').set_input_files([png("纸单甲", "red"), png("纸单乙", "blue")])
    scan.get_by_text("已选 2 份 · 2 页", exact=True).wait_for()
    shot(page, "01-paper")
    scan.get_by_text("核对并录入", exact=True).click()
    dialog = page.get_by_role("dialog", name="核对手写单")
    dialog.locator("option[value=qwen]").wait_for(state="attached")
    dialog.get_by_text("批量识别", exact=True).click()
    dialog.get_by_text("客户运费候选", exact=False).nth(1).wait_for()
    for i in range(2):
        row = dialog.locator(".fo-ticket").nth(i)
        assert row.get_by_label("暂定运费（元）", exact=True).input_value() == ""
        row.get_by_label("暂定运费（元）", exact=True).fill("100")
        row.get_by_label("结算方式", exact=True).select_option("monthly")
        row.get_by_label("走货渠道", exact=True).select_option("line")
        row.get_by_label("已核对", exact=False).check()
    shot(page, "02-recognized")
    dialog.get_by_text("录入待确认", exact=True).click()
    page.locator(".finance-order-grid tr").nth(2).wait_for()
    assert len(w.repo.daily_orders(MONTH)) == 2
    page.get_by_text("全选筛选结果", exact=True).click()
    page.locator(".finance-order-batch").get_by_text("确认发货", exact=True).click()
    page.locator("dialog[open] footer .primary-btn").click()
    page.locator("dialog[open]").wait_for(state="hidden")
    page.get_by_text("全选筛选结果", exact=True).click()
    page.locator(".finance-order-batch").get_by_text("对账结算", exact=True).click()
    dialog = page.get_by_role("dialog", name="客户对账结算")
    dialog.get_by_label("结算客户", exact=True).select_option(str(first(w.repo, "finance_parties", "name='寄付散客'")))
    dialog.get_by_label("调整金额", exact=True).fill("10")
    dialog.get_by_text("预览分摊", exact=True).click()
    dialog.get_by_text("结算 190.00", exact=False).wait_for()
    shot(page, "03-settlement")
    dialog.get_by_text("确认结算", exact=True).click()
    dialog.wait_for(state="hidden")
    page.get_by_text("全选筛选结果", exact=True).click()
    page.get_by_text("批量制证", exact=True).click()
    dialog = page.get_by_role("dialog", name="开单批量制证")
    dialog.get_by_text("预览凭证", exact=True).click()
    dialog.get_by_text("确认本张入账", exact=True).wait_for()
    shot(page, "04-posting")
    dialog.get_by_text("确认所选入账", exact=True).click()
    page.locator(".bf-confirm [data-bf-ok]").click()
    dialog.get_by_text("记-2026-02-0001", exact=False).wait_for()
    (result,) = w.repo.list_vouchers(month=MONTH, status="unreviewed")
    documents = w.repo.voucher_documents(result["id"])
    assert len(documents["sources"]) == 2


def test_voucher_inbox_and_phone_batch_conserve_pages(workbench):
    w = workbench
    page = w.page
    w.visit()
    page.locator("[data-voucher-new]").click()
    voucher_dialog = page.locator("dialog[data-voucher-dialog]")
    for width, height in [(1440, 900), (390, 844), (320, 710)]:
        page.set_viewport_size({"width": width, "height": height})
        shot(page, f"08-voucher-{width}")
    page.set_viewport_size({"width": 1440, "height": 900})
    desk = page.locator("dialog.fs-desk")
    with page.expect_file_chooser() as opener:
        voucher_dialog.locator("[data-voucher-upload]").click()
    opener.value.set_files([png("暂存一", "aqua"), png("暂存二", "navy")])
    desk.get_by_text("已选 2 份 · 2 页", exact=True).wait_for()
    desk.get_by_role("button", name="关闭", exact=True).click()
    voucher_dialog.locator("[data-dialog-close]").click()
    voucher_dialog.wait_for(state="hidden")
    assert not w.repo.list_vouchers(month=MONTH)
    assert len(w.repo.scan_inbox("voucher")["items"]) == 2
    for day in ("10", "11"):
        data = voucher(("1001", "15", ""), ("500101", "", "15"), date=MONTH + "-" + day)
        save(w.repo.create_draft, dict(data, post=True))
    w.visit()
    page.locator("[data-voucher-select-all]").check()
    page.locator("[data-voucher-multi-scan]").click()
    desk.get_by_text("个人暂存 2", exact=True).wait_for()
    selector = desk.get_by_label("当前单据", exact=True)
    numbers = selector.locator("option").all_text_contents()
    assert len(numbers) == 2
    desk.get_by_text("手机扫描", exact=True).click()
    desk.locator(".fs-phone img").wait_for()
    phone = w.ctx.new_page()
    phone.set_viewport_size({"width": 390, "height": 844})
    phone.set_default_timeout(12000)
    phone.goto(w.base + "/line-camera#" + w.invites[-1])
    phone.locator("#phone-open").click()
    desk.get_by_text("确认连接 · ", exact=False).click()
    phone.get_by_text(numbers[0], exact=False).wait_for()
    desk.get_by_text("手机已连接", exact=True).wait_for()
    assert desk.get_by_text("拍一页", exact=True).is_enabled()
    shot(page, "05-voucher-connected")
    phone.evaluate("window.dispatchEvent(new Event('offline'))")
    phone.get_by_text("画面已暂停，回到前台并保持联网。", exact=True).wait_for()
    assert phone.locator("#phone-next").is_hidden()
    with phone.expect_file_chooser() as pick:
        phone.locator("#phone-files").click()
    pick.value.set_files([png("甲一", "purple"), png("甲二", "orange")])
    assert len(w.repo.scan_inbox("voucher")["items"]) == 2
    phone.evaluate("window.dispatchEvent(new Event('online'))")
    phone.locator("#phone-next").wait_for()
    phone.locator("#phone-next").click()
    desk.get_by_text("个人暂存 4", exact=True).wait_for()
    page.wait_for_function("document.querySelector('.fs-desk select').value==='1'")
    phone.get_by_text(numbers[1], exact=False).wait_for()
    phone.locator("#phone-add").click()
    desk.get_by_text("已选 1 份 · 1 页", exact=True).wait_for()
    selector.select_option("0")
    desk.get_by_text("已选 2 份 · 2 页", exact=True).wait_for()
    desk.get_by_text("按分组归档", exact=True).click()
    page.locator(".bf-confirm [data-bf-ok]").click()
    desk.get_by_text("已完成 2 张单据的原件归档。", exact=True).wait_for()
    docs = {
        v["voucher_no"]: w.repo.scan_documents("voucher", v["id"])["items"] for v in w.repo.list_vouchers(month=MONTH)
    }
    assert [p["file_name"] for p in docs[numbers[0]]] == ["甲一.png", "甲二.png"]
    assert len(docs[numbers[1]]) == 1 and docs[numbers[1]][0]["file_name"].startswith("手机扫描-")
    assert len(w.repo.scan_inbox("voucher")["items"]) == 2
    desk.get_by_text("结束连接", exact=True).click()
    desk.get_by_role("button", name="关闭", exact=True).click()
    phone.close()


def test_range_capture_resumes_only_failed_account_day(workbench):
    w = workbench
    page = w.page
    seen, lookups = [], []
    code = uuid4().hex[:15]

    def read(method, path, **kwargs):
        assert path.endswith("/finance-shipping-day")
        params = kwargs["payload"]["params"]
        if "day" not in params:
            lookups.append(params["source"])
            note = "测试寄件部" if len(lookups) == 1 else "新寄件部"
            return {"ok": True, "data": {
                "source": "best", "accounts": ["B-TEST"], "account_names": {"B-TEST": note}
            }}
        seen.append((params["day"], kwargs["payload"]["request_id"]))
        assert params["account"] == "B-TEST"
        if len(seen) == 1:
            return {"ok": False, "error": {"code": "SHIPPING_SOURCE_INCOMPLETE"}}
        rows = (
            []
            if params["day"].endswith("11")
            else [
                {
                    "waybill_no": code,
                    "quantity_lines": "2",
                    "sender_name": "寄件测试",
                    "revenue": "1000",
                    "parcels": [{"number": code + str(i), "status": "SITE_SEND"} for i in (1, 2)],
                }
            ]
        )
        return {
            "ok": True,
            "data": dict(params, captured_at="2026-02-14T00:00:00+00:00", complete=True, count=len(rows), rows=rows),
        }

    w.app._agent_request = read
    w.visit("/orders")
    page.get_by_text("拉取寄件", exact=True).click()
    dialog = page.get_by_role("dialog", name="按范围拉取寄件")
    dialog.get_by_label("开单起日", exact=True).fill(MONTH + "-10")
    dialog.get_by_label("开单止日", exact=True).fill(MONTH + "-11")
    dialog.get_by_role("checkbox", name="百世", exact=True).check()
    dialog.get_by_role("checkbox", name="百世 测试寄件部 · B-TEST", exact=True).check()
    dialog.get_by_text("开始归集", exact=True).click()
    page.locator(".bf-confirm [data-bf-ok]").click()
    dialog.get_by_text("续查未完成的 1 项", exact=True).wait_for()
    assert dialog.get_by_text("百世 · 测试寄件部 · B-TEST", exact=True).count() == 2
    assert w.errors == ["409 /finance/business/pull"]
    w.errors.clear()
    assert not w.repo.daily_orders(MONTH)
    dialog.get_by_text("无数据", exact=True).wait_for()
    dialog.get_by_text("查看开单表", exact=True).click()
    page.get_by_text("拉取寄件", exact=True).click()
    dialog.get_by_text("百世 · 新寄件部 · B-TEST", exact=True).first.wait_for()
    assert lookups == ["best", "best"] and len(seen) == 2
    assert not dialog.get_by_role("checkbox", name="百世", exact=True).is_checked()
    dialog.get_by_text("续查未完成的 1 项", exact=True).click()
    dialog.get_by_text("所选范围已核对完成。", exact=True).wait_for()
    assert [s[0] for s in seen] == [MONTH + "-10", MONTH + "-11", MONTH + "-10"]
    assert seen[0][1] == seen[2][1]
    shot(page, "06-capture")
    dialog.get_by_text("查看开单表", exact=True).click()
    page.locator(".finance-order-grid").get_by_text(code, exact=False).first.wait_for()
    (row,) = w.repo.daily_orders(MONTH)
    assert row["own_no"] == code and len(row["raw"]["parcels"]) == 2 and row["revenue"] is None


def test_yunda_capture_separates_xinxiang_before_statement(workbench):
    w, day = workbench, MONTH + "-13"
    names = {"YD-A": "混合寄件", "YD-B": "新湘寄件"}
    numbers = [str(123450000000000000 + i) for i in range(5)]
    groups = {"YD-A": ["ordinary", "xinxiang", "pending"], "YD-B": ["xinxiang", "xinxiang"]}

    def read(method, path, **kwargs):
        assert method == "POST" and path.endswith("/finance-shipping-day")
        params = kwargs["payload"]["params"]
        assert params["source"] == "yunda"
        if "day" not in params:
            return {"ok": True, "data": dict(source="yunda", accounts=list(names), account_names=names)}
        assert params["day"] == day
        account = params["account"]
        start = 0 if account == "YD-A" else 3
        rows = [
            dict(waybill_no=numbers[i], finance_route=route, sender_name="示例寄件人", quantity_lines="1")
            for i, route in enumerate(groups[account], start)
        ]
        return {"ok": True, "data": dict(params, captured_at="2026-02-14T00:00:00+00:00",
                                           complete=True, count=len(rows), rows=rows)}

    w.app._agent_request = read
    save(w.repo.manage_book, dict(action="update", id=w.repo.book_id, revision=1, company="示例物流", name="寄件演示账套"))
    w.visit("/orders")
    page = w.page
    page.get_by_text("拉取寄件", exact=True).click()
    dialog = page.get_by_role("dialog", name="按范围拉取寄件")
    for label in ("开单起日", "开单止日"):
        dialog.get_by_label(label, exact=True).fill(day)
    dialog.get_by_role("checkbox", name="韵达", exact=True).check()
    for account, title in names.items():
        dialog.get_by_role("checkbox", name=f"韵达 {title} · {account}", exact=True).check()
    dialog.get_by_text("开始归集", exact=True).click()
    page.locator(".bf-confirm [data-bf-ok]").click()
    dialog.get_by_text("查询已结束，请核对清单中的变更和异常。", exact=True).wait_for()
    dialog.get_by_text("新湘剔除 3 票 · 归属待核实 1 票", exact=False).wait_for()
    mixed, only = dialog.locator(".fo-results tbody tr").all()
    assert "读取 3 · 新增 1" in mixed.inner_text() and numbers[2] in mixed.inner_text()
    assert "取件员缺失或归属冲突" in mixed.inner_text()
    assert "读取 2 · 新增 0" in only.inner_text() and "新湘剔除 2 · 归属待核实 0" in only.inner_text()
    shot(page, "xx-capture")
    page.set_viewport_size({"width": 320, "height": 720})
    results = dialog.locator(".fo-results .finance-book-wrap")
    results.scroll_into_view_if_needed()
    assert results.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    assert mixed.locator("td").last.bounding_box()["width"] > 200
    shot(page, "xx-capture-mobile")
    page.set_viewport_size({"width": 1440, "height": 900})
    dialog.get_by_text("查看开单表", exact=True).click()
    table = page.locator(".finance-order-grid")
    table.get_by_text(numbers[0], exact=False).first.wait_for()
    visible = table.inner_text()
    assert all(n not in visible for n in numbers[1:])
    assert [r["own_no"] for r in w.repo.daily_orders(MONTH)] == numbers[:1]
    assert not w.repo.list_vouchers(month=MONTH) and not w.repo.xinxiang_list(MONTH)["items"]


def test_preview_and_submit_501_source_rows(workbench):
    from decimal import Decimal

    w = workbench
    page = w.page
    page.set_default_timeout(90000)
    candidates = [dict(own_no=uuid4().hex, open_date=MONTH + "-12", channel="line") for _ in range(501)]
    for k in (0, 500):
        save(w.repo.save_business, "orders", {"rows": candidates[k : k + 500]})
    rows = w.repo.daily_orders(MONTH)
    assert len(rows) == 501
    for k in (0, 500):
        items = [dict(id=r["id"], revision=r["revision"], revenue="1") for r in rows[k : k + 500]]
        save(w.repo.save_business, "dispatch", {"items": items})
    w.visit("/orders")
    page.get_by_text("全选筛选结果", exact=True).click()
    page.get_by_text("批量制证", exact=True).click()
    dialog = page.get_by_role("dialog", name="开单批量制证")
    dialog.get_by_label("统一客户", exact=True).select_option(str(first(w.repo, "finance_parties", "name='寄付散客'")))
    dialog.get_by_text("填入未指定行", exact=True).click()
    dialog.get_by_text("预览凭证", exact=True).click()
    dialog.get_by_text("已核对 501 笔来源。", exact=False).wait_for()
    assert dialog.get_by_text("确认本张入账", exact=True).count() == 6
    dialog.get_by_text("确认所选入账", exact=True).click()
    page.locator(".bf-confirm [data-bf-ok]").click()
    dialog.get_by_text("记-2026-02-0006", exact=False).wait_for()
    history = w.repo.import_history(MONTH)
    assert len(history) == 501 and sum(Decimal(t["amount"]) for t in history) == 501
    assert len(w.repo.list_vouchers(month=MONTH, status="unreviewed")) == 6


def test_pool_distribute_undo_and_keep_one_unassigned(workbench):
    w = workbench
    page = w.page
    for day in ("16", "17"):
        data = voucher(("1001", "8", ""), ("500101", "", "8"), date=MONTH + "-" + day)
        save(w.repo.create_draft, dict(data, post=True))
    w.visit()
    page.locator("[data-voucher-select-all]").check()
    page.locator("[data-voucher-multi-scan]").click()
    desk = page.locator("dialog.fs-desk")
    selector = desk.get_by_label("当前单据", exact=True)
    numbers = selector.locator("option").all_text_contents()
    mode = desk.get_by_label("扫描方式", exact=True)
    mode.select_option("pool")
    names = ["第一页", "第二页", "第三页", "第四页", "第五页"]
    colors = ["coral", "palegreen", "yellow", "blue", "pink"]
    desk.locator('input[type="file"]').set_input_files([png(n, c) for n, c in zip(names, colors)])
    desk.get_by_text("已选 5 份 · 5 页", exact=True).wait_for()
    for width, height in [(390, 844), (320, 640), (667, 375), (720, 450)]:
        page.set_viewport_size({"width": width, "height": height})
        shot(page, f"07-inbox-{width}")
        assert desk.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    page.set_viewport_size({"width": 1440, "height": 900})

    def assign(slot, indices):
        selector.select_option(str(slot))
        desk.get_by_text("取消勾选", exact=True).click()
        for pos in indices:
            desk.get_by_label("选择 " + names[pos] + ".png", exact=True).check()
        desk.get_by_text("分配至当前单据", exact=True).click()
        desk.get_by_text("已分配给 " + numbers[slot], exact=False).wait_for()
        page.wait_for_function("!document.querySelector('.fs-desk select').disabled")

    assign(0, [1, 0])
    mode.select_option("direct")
    desk.get_by_text("已选 2 份 · 2 页", exact=True).wait_for()
    desk.get_by_text("撤销分配", exact=True).click()
    desk.get_by_text("已选 0 份 · 0 页", exact=True).wait_for()
    mode.select_option("pool")
    assign(0, [0, 1])
    assign(1, [2, 3])
    mode.select_option("direct")
    desk.get_by_text("已选 2 份 · 2 页", exact=True).wait_for()
    desk.get_by_text("按分组归档", exact=True).click()
    page.locator(".bf-confirm [data-bf-ok]").click()
    desk.get_by_text("已完成 2 张单据的原件归档。", exact=True).wait_for()
    docs = {
        v["voucher_no"]: w.repo.scan_documents("voucher", v["id"])["items"] for v in w.repo.list_vouchers(month=MONTH)
    }
    for pos, number in enumerate(numbers):
        assert [p["file_name"] for p in docs[number]] == [x + ".png" for x in names[2 * pos : 2 * pos + 2]]
    (remaining,) = w.repo.scan_inbox("voucher")["items"]
    assert remaining["file_name"] == "第五页.png"


def test_lost_upload_reply_retries_only_once_and_keeps_failed_file_separate(workbench):
    w = workbench
    page = w.page
    attempts = []

    def lose_reply(route):
        attempts.append(route.request.headers.get("x-browser-request-uuid"))
        result = route.fetch()
        assert result.status == 200
        if len(attempts) == 1:
            route.abort("failed")
        else:
            route.fulfill(response=result)

    w.visit()
    page.route("**/finance/scans/upload*", lose_reply)
    page.locator("[data-voucher-new]").click()
    page.locator("[data-voucher-dialog] [data-voucher-choose]").click()
    desk = page.locator("dialog.fs-desk")
    desk.locator('input[type="file"]').set_input_files([png("首张", "lightgrey"), png("下一张", "cyan")])
    desk.get_by_text("重试本页", exact=True).wait_for()
    desk.get_by_text("已选 1 份 · 1 页 · 失败 1", exact=True).wait_for()
    assert len(w.repo.scan_inbox("voucher")["items"]) == 2
    desk.get_by_text("重试本页", exact=True).click()
    desk.get_by_text("已选 2 份 · 2 页", exact=True).wait_for()
    assert attempts[0] and attempts[0] == attempts[2] and attempts[0] != attempts[1]
    assert len(w.repo.scan_inbox("voucher")["items"]) == 2
    desk.get_by_text("随凭证保存", exact=True).click()
    page.get_by_text("待保存 2 份 · 2 页", exact=True).wait_for()
    assert not w.repo.list_vouchers(month=MONTH)


def test_xinxiang_transfer_excel_and_human_posting(workbench, monkeypatch):
    from console.tests import test_finance_xinxiang_browser as origin
    from console.services import finance_xinxiang
    from console.services.xinxiang_workbook import build_xinxiang_workbook
    from shared import xinxiang_reconciliation as rules
    from tests.test_finance_xinxiang_mysql import trade

    w = workbench
    day, code = origin.DAY, "000012340000000123"
    account = "yunda_default"
    page = w.page
    monkeypatch.setattr(rules, "PICKERS", origin.PICKERS)
    monkeypatch.setattr(finance_xinxiang, "PICKERS", origin.PICKERS)
    w.app._receipt_attachment_context = lambda: {"_console_principal": {"actor_id": "7"}}
    w.app.settings = SimpleNamespace(app_title="测试", agent_timeout_seconds=2)
    rows = [{"发件日期": day, "运单编号": code, "件数": 3, "结算重量": "20", "录单运费": "100",
             "取件员": origin.PICKERS[0]}]
    doc = rules.build_statement(rows, start=day, end=day)
    charges, calls = [], []

    def upstream(method, path, *, payload, **kwargs):
        if path.endswith("xinxiang-reconciliation"):
            return {"ok": True, "data": {"date": day, "account_id": account, "rows": rows, "errors": []}}
        assert method == "POST" and path.endswith("platform-prepay-bills")
        params = payload["params"]
        assert params == {"platform": "yunda", "account_id": account, "action": "waybill_detail", "waybills": [code]}
        calls.append(params)
        return {"ok": True, "data": {**params, "fetched_at": day + " 16:05:03", "total": len(charges), "rows": charges}}

    w.app._agent_request = upstream
    save(w.repo.manage_book, dict(action="update", id=w.repo.book_id, revision=1, company="示例物流", name="演示账套"))
    save(w.repo.create_party, {"name": "新湘", "party_type": "customer"})
    save(w.repo.create_account, {"code": "112399", "name": "面单预付"})
    save(w.repo.create_account, {"code": "500199", "name": "开单提成"})
    page.route("**/modules/finance/xinxiang", lambda route: route.fulfill(content_type="text/html",
                                                                           body=origin._render(can_manage=True)))
    page.goto(w.base + origin.URL)
    page.locator("[data-xx-query]").click()
    page.locator("[data-xx-transfer]").wait_for()
    page.locator("#xx-book").select_option(str(w.repo.book_id))
    shot(page, "xx-source")
    page.set_viewport_size({"width": 320, "height": 720})
    shot(page, "xx-source-320")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator("[data-xx-import]").click()
    page.wait_for_url("**/modules/finance?**#imports")
    panel = page.locator("[data-panel=imports]")
    panel.get_by_text("未匹配实扣", exact=False).first.wait_for()
    assert panel.get_by_role("button", name="预览凭证").count() == 0
    shot(page, "xx-missing")
    # Use the existing Yunda page, its actual charge endpoint and split income/expense columns.
    from console.tests import test_finance_platform_bills_browser as platform

    detail = platform.yunda_split_detail(code, day, [("", "100"), ("0", "6.00"), ("1.00", "")])
    page.route("**/modules/finance/yunda-bills?*",
               lambda route: route.fulfill(content_type="text/html", body=platform._render("yunda")))
    page.route("**/finance/platform-bills/yunda?*", lambda route: route.fulfill(json={
        "ok": "action=detail" in route.request.url, "data": {**detail, "account_id": account},
        "message": "本测试仅提供交易明细",
    }))
    original_id = panel.get_by_label("结账期间").input_value()
    panel.get_by_role("button", name="查看韵达明细").click()
    page.click("[data-bill-save]")
    assert page.input_value("[data-bill-start]") == page.input_value("[data-bill-end]") == day
    page.locator(".pb-collect [role=status]").filter(has_text="-105.00").wait_for()
    assert page.input_value("[data-bill-map=book]") == str(w.repo.book_id)
    shot(page, "xx-yunda")
    page.click("[data-bill-commit]")
    page.get_by_role("link", name="返回新湘结账单").click()
    page.wait_for_url("**/modules/finance?**#imports")
    assert w.requests.count(("POST", "/finance/business/charges")) == 1
    assert panel.get_by_label("结账期间").input_value() == original_id
    assert len(calls) == 1
    charges.extend(trade(code, "TRADE-" + str(i), cost, day=day) for i, cost in enumerate(("100", "6", "-1")))
    panel.get_by_role("button", name="重新拉取实扣").click()
    panel.get_by_text("本次新增 0 笔", exact=False).wait_for()
    panel.locator(".xx-ledger-amount").get_by_text("108.60 元", exact=True).wait_for()
    assert panel.get_by_text("5.00", exact=True).count() == 1
    assert not panel.get_by_label("面单对应科目").input_value()
    panel.get_by_label("面单对应科目").select_option("112399")
    panel.get_by_label("提成收入科目").select_option("500199")
    panel.get_by_role("checkbox", name="已核对本次", exact=False).check()
    for width, height in [(1440, 900), (390, 844), (320, 720), (667, 375), (720, 450)]:
        page.set_viewport_size({"width": width, "height": height})
        shot(page, f"xx-review-{width}")
        if width < 768 and (folder := os.getenv("BOYI_BOOK_SHOTS")):
            panel.locator(".xx-ledger-amount").evaluate(
                "el => scrollBy({top: el.getBoundingClientRect().top - 82, behavior: 'instant'})")
            page.screenshot(animations="disabled", path=Path(folder) / f"xx-amount-{width}.png")
            page.evaluate("scrollTo({top: 0, behavior: 'instant'})")
    page.set_viewport_size({"width": 1440, "height": 900})
    preview = panel.get_by_role("button", name="预览凭证")
    preview.click()
    dialog = page.get_by_role("dialog", name="新湘结账单 · 凭证预览")
    dialog.wait_for()
    shot(page, "xx-preview")
    dialog.get_by_role("button", name="取消", exact=True).click()
    assert not w.repo.list_vouchers(month=day[:7])
    page.set_viewport_size({"width": 390, "height": 844})
    preview.click()
    dialog.wait_for()
    shot(page, "xx-preview-phone")
    dialog.get_by_role("button", name="确认记账").click()
    panel.get_by_text("已全部入账", exact=False).wait_for()
    page.set_viewport_size({"width": 1440, "height": 900})
    panel.get_by_role("button", name="Excel 补录").click()
    excel = page.get_by_role("dialog", name="Excel 补录新湘结账单")
    excel.locator('input[type="file"]').set_input_files({
        "name": "测试结账单.xlsx", "mimeType": finance_xinxiang._XLSX, "buffer": build_xinxiang_workbook(doc),
    })
    shot(page, "xx-excel")
    excel.get_by_role("button", name="核对并导入").click()
    page.locator(".bf-confirm [data-bf-ok]").click()
    excel.wait_for(state="detached")
    panel.get_by_text("已全部入账", exact=False).wait_for()
    assert len(w.repo.xinxiang_list(day[:7])["items"]) == 1
    (voucher,) = w.repo.list_vouchers(month=day[:7])
    lines = w.repo.get_voucher(voucher["id"])["lines"]
    assert [line["account_code"] for line in lines] == ["112201", "112301", "112399", "112399", "500199"]
    panel.get_by_text("整张凭证应收 108.60 元", exact=False).wait_for()
    shot(page, "xx-posted")
    panel.get_by_label("业务来源").select_option("history")
    panel.get_by_role("button", name="结账单 #", exact=False).click()
    panel.get_by_text("已全部入账", exact=False).wait_for()
    assert len(calls) == 3
    charges.append(trade(code, "TRADE-3", "-2", day=day))
    panel.get_by_role("button", name="重新拉取实扣").click()
    panel.locator(".xx-ledger-amount").get_by_text("-2.00 元", exact=True).first.wait_for()
    assert panel.get_by_label("提成收入科目").count() == 0
    shot(page, "xx-refund")
    panel.get_by_role("button", name=voucher["voucher_no"]).click()
    page.locator("dialog[open]").first.wait_for()
    assert w.requests.count(("POST", "/finance/imports/commit")) == 1


@pytest.mark.parametrize("source", ["system", "excel"])
def test_xinxiang_auto_pull_then_review_only(workbench, monkeypatch, source):
    from console.tests import test_finance_xinxiang_browser as origin
    from console.services import finance_xinxiang
    from console.services.xinxiang_workbook import build_xinxiang_workbook
    from shared import xinxiang_reconciliation as rules
    from tests.test_finance_xinxiang_mysql import trade

    w, day, page = workbench, origin.DAY, workbench.page
    account = "yunda_default"
    code = "000012340000000456" if source == "system" else "000012340000000457"
    monkeypatch.setattr(rules, "PICKERS", origin.PICKERS)
    monkeypatch.setattr(finance_xinxiang, "PICKERS", origin.PICKERS)
    w.app._receipt_attachment_context = lambda: {"_console_principal": {"actor_id": "7"}}
    w.app.settings = SimpleNamespace(app_title="测试", agent_timeout_seconds=2)
    rows = [{"发件日期": day, "运单编号": code, "件数": 3, "结算重量": "20", "录单运费": "100",
             "取件员": origin.PICKERS[0]}]
    doc = rules.build_statement(rows, start=day, end=day)
    charges = [trade(code, "EXAMPLE-01", "106.00", day=day), trade(code, "EXAMPLE-02", "-1.00", day="2026-02-01")]
    calls, ready = [], threading.Event()

    def upstream(method, path, *, payload, **kwargs):
        if path.endswith("xinxiang-reconciliation"):
            return {"ok": True, "data": {"date": day, "account_id": account, "rows": rows, "errors": []}}
        assert path.endswith("platform-prepay-bills") and kwargs["console_principal"]["actor_id"] == "7"
        params = payload["params"]
        assert params == {"platform": "yunda", "action": "waybill_detail", "account_id": account, "waybills": [code]}
        calls.append(params)
        assert ready.wait(15)
        if len(calls) == 2:
            return {"ok": False, "error_code": "AUTH_REQUIRED", "error": "private upstream text"}
        return {"ok": True, "data": {**params, "fetched_at": "2026-02-01 13:21:48", "rows": charges, "total": 2}}

    w.app._agent_request = upstream
    title = "系统直导" if source == "system" else "表格补录"
    save(w.repo.manage_book, dict(action="update", id=w.repo.book_id, revision=1, company="示例物流" + title, name=title))
    panel = page.locator("[data-panel=imports]")
    try:
        if source == "system":
            page.route("**/modules/finance/xinxiang", lambda route: route.fulfill(content_type="text/html",
                                                                               body=origin._render(can_manage=True)))
            page.goto(w.base + origin.URL)
            page.locator("[data-xx-query]").click()
            page.locator("[data-xx-transfer]").wait_for()
            page.locator("#xx-book").select_option(str(w.repo.book_id))
            page.locator("[data-xx-import]").click()
            page.wait_for_url("**/modules/finance?**#imports")
        else:
            page.goto(w.base + f"/modules/finance?book_id={w.repo.book_id}&period={day[:7]}&kind=xinxiang#imports")
            panel.get_by_role("button", name="Excel 补录").click()
            excel = page.get_by_role("dialog", name="Excel 补录新湘结账单")
            excel.locator('input[type="file"]').set_input_files({
                "name": "新湘演示.xlsx", "mimeType": finance_xinxiang._XLSX, "buffer": build_xinxiang_workbook(doc)})
            excel.get_by_role("button", name="核对并导入").click()
            page.locator(".bf-confirm [data-bf-ok]").wait_for()
            assert not calls
            shot(page, "xx-excel-confirm")
            page.locator(".bf-confirm [data-bf-ok]").click()
            excel.wait_for(state="detached")
        panel.get_by_text("正在按 1 票运单号拉取", exact=False).wait_for()
        assert not panel.get_by_role("button", name="预览凭证").count()
        assert panel.get_by_role("button", name="重新拉取实扣").is_disabled()
        shot(page, f"xx-auto-loading-{source}")
    finally:
        ready.set()
    panel.get_by_text("本次新增 2 笔", exact=False).wait_for()
    panel.locator(".xx-ledger-amount").get_by_text("108.60 元", exact=True).wait_for()
    assert len(calls) == 1 and panel.get_by_text("5.00", exact=True).count() == 1
    assert not w.repo.list_vouchers(month=day[:7])
    assert w.requests.count(("POST", "/finance/business/charges")) == 0
    assert w.requests.count(("POST", "/finance/imports/xinxiang")) == 1
    shot(page, f"xx-auto-matched-{source}")
    panel.get_by_role("button", name="重新拉取实扣").click()
    panel.get_by_role("alert").filter(has_text="韵达账号未登录").wait_for()
    assert not panel.get_by_role("button", name="预览凭证").count() and "private upstream" not in panel.inner_text()
    shot(page, f"xx-auto-failure-{source}")
    panel.get_by_role("button", name="重新拉取实扣").click()
    panel.get_by_text("本次新增 0 笔", exact=False).wait_for()
    assert len(calls) == 3 and not w.repo.list_vouchers(month=day[:7])
    assert not w.requests.count(("POST", "/finance/imports/commit"))
    assert len(w.repo.xinxiang_list(day[:7])["items"]) == 1
