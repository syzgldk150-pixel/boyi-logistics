"""派件运费结算单 PDF（2026-12-03）：浏览器里生成 A4 横向 PDF，多页时每页重复表头，最后一页有合计、说明与签字栏。

数据均为虚构；用 pypdf 核对页数与页面尺寸，用 pypdfium2 渲染最后一页核对不是空白页。
"""
import base64
import io
from pathlib import Path
from urllib.parse import urlparse

import pytest

CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"
PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>结算单 PDF 样例</title>
<link rel="stylesheet" href="/static/style.css"></head><body><main><h1>结算单 PDF 样例</h1></main>
<script src="/static/table_pdf.js"></script><script src="/static/delivery_settlement_pdf.js"></script></body></html>"""


def settlement(lines: int, *, to_pay=True) -> dict:
    return {
        "id": 12, "driver_id": 1, "driver_name": "测试司机", "status": "paid", "item_count": lines,
        "delivery_total": "100.0000", "value_added_total": "20.0000", "extra_fee_total": "5.0000", "payable_total": "125.0000",
        "to_pay_total": "300.0000" if to_pay else None, "arrival_from": "2026-01-01", "arrival_to": "2026-01-05",
        "note": "虚构样例", "created_by": "测试员", "created_at": "2026-01-06T09:00:00", "paid_by": "测试员",
        "paid_at": "2026-01-07T10:00:00", "voided_by": None, "voided_at": None, "revision": 2,
        "lines": [{"tracking_number": f"SYN{index:06d}", "arrival_date": "2026-01-02", "pieces": 1, "settlement_weight": "12.5000",
                   "delivery_fee": "4.0000", "value_added_total": "0.0000", "extra_fee": "1.0000" if index % 7 == 0 else "0.0000",
                   "extra_fee_reason": "虚构上楼费" if index % 7 == 0 else "", "payable_total": "4.0000",
                   "to_pay_amount": ("10.0000" if to_pay else None)} for index in range(lines)],
    }


@pytest.fixture(scope="module")
def page():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required")
        with runtime.chromium.launch() as browser:
            context = browser.new_context()
            tab = context.new_page()

            def serve(route):
                parsed = urlparse(route.request.url)
                if parsed.netloc != "console.test":
                    return route.abort()
                if parsed.path == "/":
                    return route.fulfill(content_type="text/html", body=PAGE)
                file = CONSOLE_DIR / parsed.path.lstrip("/")
                return route.fulfill(path=str(file)) if parsed.path.startswith("/static/") and file.is_file() \
                    else route.fulfill(status=404, body="")

            tab.route("**/*", serve)
            tab.goto(f"{ORIGIN}/")
            yield tab


def build(page, data) -> bytes:
    encoded = page.evaluate("""async (data) => {
        const blob = await window.BoyiTablePdf.build(window.BoyiDeliverySettlementPdf.spec(data));
        const bytes = new Uint8Array(await blob.arrayBuffer());
        let text = ""; for (const byte of bytes) text += String.fromCharCode(byte);
        return btoa(text);
    }""", data)
    return base64.b64decode(encoded)


def test_multi_page_pdf_is_a4_landscape_with_tail_on_last_page(page):
    pypdf = pytest.importorskip("pypdf")
    raw = build(page, settlement(40))
    assert raw.startswith(b"%PDF-1.4") and raw.rstrip().endswith(b"%%EOF")
    reader = pypdf.PdfReader(io.BytesIO(raw))
    assert len(reader.pages) >= 2
    for item in reader.pages:
        assert round(float(item.mediabox.width)) == 842 and round(float(item.mediabox.height)) == 595
    pdfium = pytest.importorskip("pypdfium2")
    document = pdfium.PdfDocument(raw)
    image = document[len(document) - 1].render(scale=0.5).to_pil().convert("L")
    dark = sum(1 for value in image.getdata() if value < 128)
    assert dark > 100  # 最后一页有表格、合计与签字栏，不是空白页
    out = CONSOLE_DIR.parent / ".task_tmp" / "settlement-pdf"
    out.mkdir(parents=True, exist_ok=True)
    document[0].render(scale=1).to_pil().save(out / "page1.png")
    document[len(document) - 1].render(scale=1).to_pil().save(out / "last.png")


def test_old_settlement_without_to_pay_still_builds(page):
    pypdf = pytest.importorskip("pypdf")
    raw = build(page, settlement(3, to_pay=False))
    assert len(pypdf.PdfReader(io.BytesIO(raw)).pages) == 1
    spec = page.evaluate("(data) => window.BoyiDeliverySettlementPdf.spec(data)", settlement(1, to_pay=False))
    assert spec["title"] == "派件运费结算单"
    assert spec["rows"][0][-1] == "未记录" and spec["totals"][-1] == "未记录"
    assert spec["columns"][-1]["label"] == "到付" and spec["signatures"] == ["司机签字", "经办人", "日期"]
    assert page.evaluate("(data) => window.BoyiDeliverySettlementPdf.filename(data)", {"id": 3, "driver_name": "a/b"}) \
        == "派件运费结算单_3_a_b.pdf"

def test_pricing_source_in_pdf(page):
    data = settlement(2)
    data["lines"][0]["date_source"] = "settlement"
    data["lines"][1]["date_source"] = "arrival"
    spec = page.evaluate("(data) => window.BoyiDeliverySettlementPdf.spec(data)", data)
    assert spec["columns"][2]["label"] == "计费日期"
    assert [row[2]["sub"] for row in spec["rows"]] == ["融辉结算日", "首次到货日"]
    assert build(page, data).startswith(b"%PDF-1.4")
