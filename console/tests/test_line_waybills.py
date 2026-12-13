from io import BytesIO
from types import SimpleNamespace
from urllib.parse import urlsplit

import cv2
import numpy as np
import pytest
from openpyxl import Workbook, load_workbook

from console.line_import import LineError, read_sheet
from console.line_scan import process
from console.line_waybills import normalize
from console.services.line_waybills import _excel
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser
from shared.identity_routes import console_permission

ROW = dict(
    id=4,
    own_no="000124",
    open_date="2026-12-13",
    destination="衡阳",
    pieces=3,
    company=None,
    downstream=None,
    cost="0.00",
    revenue="150.00",
    archive="未存档",
    revision=1,
    confirmed=0,
    boyi_no=None,
    payment=None,
    arrival=None,
)


def sheet():
    wb = Workbook()
    ws = wb.active
    ws.append(["长沙托运单", "2026. 12. 13"])
    ws.append(["目的地", "运单号", "基本运费", "总金额", "现付", "中转公司", "中转费", "单号", "日期", "日期"])
    ws.append(["衡阳", 124, 100, 150, 150, "测试专线", 0, "00980", "2026-12-14", None])
    ws["B3"].number_format = "000000"
    stream = BytesIO()
    wb.save(stream)
    return stream.getvalue()


def test_handwritten_sheet_keeps_two_numbers_zero_cost_and_dates():
    data = read_sheet(sheet())
    assert data == [
        dict(
            destination="衡阳",
            own_no="000124",
            open_date="2026-12-13",
            revenue="150.00",
            payment="现付",
            company="测试专线",
            cost="0.00",
            downstream="00980",
            arrival="2026-12-14",
            line=3,
        )
    ]
    with pytest.raises(LineError):
        read_sheet(b"bad")
    for company in ["百世", "韵达快运", "融辉物流"]:
        with pytest.raises(LineError):
            normalize(dict(ROW, company=company))
    for amount in ("1.234", "-2", "NaN", "1,00"):
        with pytest.raises(LineError):
            normalize(dict(ROW, cost=amount))


def test_export_no_formula_or_duplicate_pending():
    data = _excel(dict(rows=[ROW, dict(ROW, confirmed=1, destination="=A1")], revenue="150.00", cost="0.00"))
    ws = load_workbook(BytesIO(data)).active
    assert ws.max_row == 3 and ws["B2"].value == "000124" and ws["D2"].data_type == "s"
    assert ws["G3"].value == 150 and ws["H3"].value == 0


def synthetic():
    image = np.zeros((1000, 1600, 3), dtype=np.uint8)
    cv2.rectangle(image, (150, 100), (1440, 890), (245, 245, 245), -1)
    cv2.putText(image, "000124", (1000, 210), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 180), 4)
    return cv2.imencode(".jpg", image)[1].tobytes()


def test_archive_uses_deployed_nas_loader_and_an_independent_directory(monkeypatch):
    from urllib.parse import unquote

    from console.services import line_waybills as service
    from shared.receipt_nas_store import NasStoreError

    keys = ("RECEIPT_NAS_URL", "RECEIPT_NAS_RW_USER", "RECEIPT_NAS_RW_PASS")
    settings = dict(zip(keys, ("https://example.invalid", "testuser", "test-only")))
    settings["RECEIPT_NAS_FOLDER"] = "/other"
    for key in (*keys, "LINE_WAYBILL_NAS_FOLDER"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(service, "load_share_settings", lambda: settings)
    store = service._store()
    assert unquote(store._url("2026/12/13/000126_123/scan.jpg")) == (
        "https://example.invalid/团队文件-物流共享资料/专线运单/2026/12/13/000126_123/scan.jpg"
    )
    monkeypatch.setenv("LINE_WAYBILL_NAS_FOLDER", "/测试专线")
    assert unquote(service._store()._url("original.jpg")).endswith("/测试专线/original.jpg")
    monkeypatch.setenv(keys[0], "https://override.invalid")
    with pytest.raises(NasStoreError):
        service._store()
    monkeypatch.setenv(keys[1], "testuser")
    monkeypatch.setenv(keys[2], "test-only")
    assert service._store()._url("scan.jpg").startswith("https://override.invalid/")


def test_perspective_and_color():
    corners, content = process(synthetic())
    assert len(corners) == 4
    img = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert img.shape[0] in range(780, 805) and img.shape[1] in range(1280, 1305)
    assert np.count_nonzero(img[:, :, 2].astype(float) - img[:, :, 0] > 100) > 100
    with pytest.raises(LineError):
        process(synthetic(), [[0, 0], [1, 1], [0, 1], [1, 0]])


def test_permissions(app, monkeypatch):
    from console.services import line_waybills

    assert console_permission("GET", "/line-waybills/image") == "line_waybills:view"
    assert console_permission("POST", "/line-waybills/archive") == "line_waybills:operate"
    monkeypatch.setattr(
        line_waybills, "current_admin_user", lambda: {"id": 1, "access_permissions": ["line_waybills:view"]}
    )
    sent = []
    app._send_json = lambda handler, code, result: sent.append(code)
    line_waybills.dispatch(app, object(), "/line-waybills/archive", {}, write=True)
    assert sent == [403]


def test_workbench_scan_and_preview(app, browser):
    document = app.template_env.get_template("line_waybills.html").render(
        app_title="测试", can_edit=True, can_import=True
    )
    changes = []
    errors = []

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path.startswith("/static/"):
            f = CONSOLE_DIR / path[1:]
            if f.is_file():
                return route.fulfill(path=f)
        if path == "/line-waybills":
            return route.fulfill(content_type="text/html", body=document)
        if path == "/line-waybills/list":
            return route.fulfill(json=dict(ok=True, rows=[ROW], total=1, page=1))
        if path.endswith("/daily"):
            return route.fulfill(
                json=dict(ok=True, rows=[dict(ROW, confirmed=1)], confirmed=1, pending=0, revenue="150.00", cost="0.00")
            )
        if path.endswith("/accounts"):
            return route.fulfill(
                json=dict(
                    ok=True,
                    rows=[
                        dict(code="1001", name="库存现金", account_type="cash"),
                        dict(code="500101", name="运费", account_type="income"),
                    ],
                )
            )
        if path.endswith("/draft") or path.endswith("/charges"):
            changes.append(req.post_data_json)
            return route.fulfill(json={"ok": True, "data": {"voucher_id": 42}})
        if path.endswith("/review"):
            return route.fulfill(
                json={
                    "ok": True,
                    "data": {
                        "rows": [
                            {
                                "id": 2,
                                "channel": "融辉",
                                "own_no": "BY0002",
                                "number": "RH001",
                                "charges": [{"id": 7, "date": "2026-12-14", "label": "中转费", "amount": "-19.0040"}],
                                "selected": [],
                                "fingerprint": "test",
                                "revision": 0,
                            }
                        ],
                        "revenue_pending": 1,
                        "cost_pending": 1,
                    },
                }
            )
        if path.endswith("/contacts"):
            return route.fulfill(
                json=dict(
                    ok=True,
                    rows=[
                        dict(
                            id=1,
                            company_name="测试专线",
                            service_area="衡阳",
                            address="测试地址",
                            phone_numbers="测试电话",
                        )
                    ],
                )
            )
        if path.endswith("/save") or path.endswith("/import"):
            changes.append(req.post_data_json)
            return route.fulfill(json=dict(ok=True, id=4, count=1))
        if path.endswith("/preview"):
            return route.fulfill(json=dict(ok=True, rows=read_sheet(sheet())))
        if path.endswith("/camera"):
            return route.fulfill(json={"ok": False, "message": "模拟未配对"})
        if path.endswith("/process"):
            import base64

            pts, image = process(synthetic())
            return route.fulfill(json=dict(ok=True, points=pts, scan=base64.b64encode(image).decode()))
        if path.endswith("/recognize"):
            return route.fulfill(json=dict(ok=True, own_no="000124"))
        if path.endswith("/archive"):
            changes.append("scan")
            return route.fulfill(json=dict(ok=True, archived=False))
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.route("**/*", serve)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6000)
        page.goto(ORIGIN + "/line-waybills")
        page.get_by_text("绑定分流", exact=True).click()
        page.locator("#lw-data select").select_option("1")
        assert "测试地址" in page.locator("[data-contact]").inner_text()
        page.locator("#lw-data [name=downstream]").fill("00008")
        page.get_by_text("保存资料", exact=True).click()
        page.locator("#lw-edit").wait_for(state="hidden")
        assert changes[0]["downstream"] == "00008" and changes[0]["own_no"] == "000124"
        page.locator('[data-lw="import"]').first.click()
        page.locator("#lw-upload input[type=file]").set_input_files(
            {"name": "test.xlsx", "mimeType": "application/octet-stream", "buffer": sheet()}
        )
        page.locator("#lw-upload button[type=submit]").click()
        page.locator("[data-commit]").click()
        page.locator("#lw-import").wait_for(state="hidden")
        assert changes[1]["items"][0]["own_no"] == "000124"
        page.get_by_text("扫描", exact=True).click()
        page.locator("#lw-scan input[type=file]").set_input_files(
            {"name": "p.jpg", "mimeType": "image/jpeg", "buffer": synthetic()}
        )
        page.wait_for_function("document.querySelector('[data-result]').textContent.includes('已识别')")
        page.locator("#lw-scan [name=own_no]").press("Tab")
        page.wait_for_function("document.querySelector('[data-recent]').textContent.includes('待存档')")
        assert changes.count("scan") == 1
        assert not errors
        page.keyboard.press("Escape")
        page.locator("#lw-scan").wait_for(state="hidden")
        page.locator('[data-lw="daily"]').first.click()
        page.get_by_text("导入账簿", exact=True).click()
        for name, value in [("ledger", "current"), ("receipt", "1001"), ("income", "500101")]:
            page.locator(f"#lw-info select[name={name}]").select_option(value)
        page.get_by_text("确认生成凭证草稿", exact=True).click()
        page.get_by_text("核对每日总开单及平台扣款", exact=True).click()
        assert changes[-1]["ledger"] == "current"
        page.get_by_text("核对 1 项", exact=True).click()
        page.locator("#lw-info input[type=checkbox]").check()
        assert "19.0040" in page.locator("#lw-info form p").last.inner_text()
        page.get_by_text("确认所选成本", exact=True).click()
        page.get_by_text("核对 1 项", exact=True).wait_for()
        assert changes[-1]["selected"] == [7]
        assert not errors
        page.keyboard.press("Escape")


def test_single_region_ocr(monkeypatch):
    from console import ocr_providers as ocr

    settings = SimpleNamespace(
        qwen_provider_mode="http_json",
        qwen_endpoint="https://test.invalid",
        qwen_api_key="",
        qwen_extra_headers={},
        qwen_model="qwen-vl",
        http_timeout_seconds=4,
        confidence_threshold=0.9,
    )

    def send(endpoint, payload, headers, timeout):
        assert timeout == 4
        assert "waybill_no" in payload["messages"][0]["content"][0]["text"]
        return {"fields": {"waybill_no": "0000124"}}

    monkeypatch.setattr(ocr, "_post_json", send)
    assert ocr.recognize_line_number(settings, b"crop") == "0000124"
    settings.qwen_provider_mode = "placeholder"
    assert ocr.recognize_line_number(settings, b"crop") == ""
