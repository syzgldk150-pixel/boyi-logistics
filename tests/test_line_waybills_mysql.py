"""End-to-end MySQL domain projection, merging, detached NAS retries and immutable snapshots."""

from contextlib import contextmanager
import os
from types import SimpleNamespace

import pytest

from console import line_waybills as lines
from console.line_import import LineError
from tests.mysql_migrated_database import database  # noqa: F401
from console.tests.test_manual_saved_print_flow import app as app, CONSOLE_DIR


@pytest.fixture
def local_only():
    if os.environ.get("AGENT_DB_HOST") != "127.0.0.1" or os.environ.get("AGENT_DB_PORT") != "33330":
        pytest.fail("Only the isolated loopback MySQL may be used.")


pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def test_merge_and_archive(local_only, database):
    @contextmanager
    def connect():
        with database._connection() as connection:
            yield connection
            connection.commit()

    repo = SimpleNamespace(connect=connect)
    row = {"own_no": "000123", "open_date": "2026-12-01"}
    with connect() as connection, connection.cursor() as cur:
        cur.execute(
            "INSERT INTO line_haul_contacts (company_name,address,remark,source_text,created_at,updated_at)"
            " VALUES ('测试专线','长沙','','',NOW(),NOW())"
        )
        cid = cur.lastrowid
        ticket = lines.enqueue(cur, row, b"raw", b"scan", "a")
        assert lines.listing(cur, {"filter": "unbound"})["total"] == 1
        assert (
            lines.save(
                cur, dict(row, company="测试专线", cost="0", revenue="12.30", downstream="0009"), "b", merge=True
            )
            == ticket
        )
        cur.execute("UPDATE line_haul_contacts SET company_name='已更名' WHERE id=%s", (cid,))
        old = lines.listing(cur, {"filter": "bound"})["rows"][0]
        assert old["company"] == "测试专线" and old["contact_snapshot"]["address"] == "长沙"
        assert old["cost"] == "0.00"
        assert lines.daily(cur, "2026-12-01")["revenue"] is None
        lines.save(cur, dict(old, confirmed=True), "c")
        from console.services.line_waybills import _read

        lines.save(cur, dict(row, arrival="2026-12-02"), "c", merge=True)
        assert lines.daily(cur, "2026-12-01")["revenue"] == "12.30"
        history = _read(cur, "history", {"id": ticket})["rows"]
        assert history[0]["snapshot"]["arrival"] == "2026-12-02"
        assert history[0]["snapshot"]["contact_snapshot"]["company_name"] == "测试专线"
        assert history[-1]["action"] == "新增"
        assert history[-1]["snapshot"]["contact_id"] is None
        with pytest.raises(LineError):
            lines.save(cur, dict(old, confirmed=True), "d")
        with pytest.raises(LineError):
            lines.save(cur, dict(row, cost="2"), "d", merge=True)
        with pytest.raises(LineError):
            lines.enqueue(cur, row, b"other", b"scan", "d")
        with pytest.raises(LineError):
            lines.save(cur, dict(row, company="韵达"), "d", merge=True)

    class Store:
        objects = {}

        def read(self, path):
            return self.objects[path]

        def put_if_absent(self, path, data):
            self.objects.setdefault(path, data)

    store = Store()
    assert not lines.flush(repo, ticket, "a", lambda: (_ for _ in ()).throw(OSError()))
    assert lines.retrieve(repo, ticket, "original", lambda: store) == b"raw"
    assert lines.flush(repo, ticket, "a", lambda: store)
    assert lines.flush(repo, ticket, "a", lambda: store)
    assert len(store.objects) == 2
    assert lines.retrieve(repo, ticket, "scan", lambda: store) == b"scan"
    with connect() as connection, connection.cursor() as cur:
        assert lines.listing(cur, {"filter": "unscanned"})["total"] == 0
        item = dict(row, own_no="000124", cost="50.00")
        lines.save(cur, item, "a", merge=True)
        existing = lines.listing(cur, {"q": "000124"})["rows"][0]
        lines.enqueue(cur, dict(item, id=existing["id"], revision=existing["revision"]), b"raw2", b"scan2", "a")
        assert lines.daily(cur, "2026-12-01")["pending"] == 1


def test_drafts_import_current_book_once(local_only, database):
    from uuid import uuid4
    from shared.finance import FinanceActor, FinanceRepository, FinanceError

    actor = FinanceActor("7", "测试会计")
    ledger = FinanceRepository(database._connection, book_id=1)
    with database._connection() as con, con.cursor() as cur:
        line_id = lines.save(
            cur,
            {"own_no": "000799", "open_date": "2026-12-13", "confirmed": True, "cost": "20", "revenue": "125"},
            "test",
        )
        con.commit()
    data = dict(
        ledger="current", id=line_id, revision=1, receipt="1001", income="500101", cost="540101", settlement="1001"
    )
    settings = ledger.get_settings()
    if not settings["start_month"]:
        with pytest.raises(FinanceError):
            ledger.import_line_ticket(data, request_id=str(uuid4()), actor=actor)
        ledger.update_settings(
            {"start_month": "2026-12", "expected_revision": settings["revision"]}, request_id=str(uuid4()), actor=actor
        )
    rid = str(uuid4())
    result = ledger.import_line_ticket(data, request_id=rid, actor=actor)
    assert ledger.import_line_ticket(data, request_id=rid, actor=actor) == result
    voucher = ledger.get_voucher(result["voucher_id"])
    assert voucher["status"] == "draft" and len(voucher["lines"]) == 4
    assert voucher["total_debit"] == voucher["total_credit"] == "145.0000"
    with pytest.raises(FinanceError):
        ledger.import_line_ticket(data, request_id=str(uuid4()), actor=actor)
    with database._connection() as con, con.cursor() as cur:
        rows = lines.daily(cur, "2026-12-13")["rows"]
        assert rows[0]["voucher_status"] == "draft"
        with pytest.raises(LineError):
            lines.save(cur, dict(rows[0], confirmed=True, revenue="20"), "test")
        cur.execute("SELECT COUNT(*) n FROM finance_gl_entries")
        assert cur.fetchone()["n"] == 0


def test_continuous_archive_via_console(local_only, database, app, monkeypatch):
    """100 browser submissions, real HTTP + MySQL, synthetic OCR and in-memory NAS."""
    import io
    from threading import Thread
    from urllib.parse import urlsplit

    from PIL import Image, ImageDraw
    from playwright.sync_api import sync_playwright

    from console.app import ConsoleHTTPServer
    from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
    from console.routes import ConsoleRouteDispatcher
    from console.services import line_waybills as svc
    from console.services.http_io import ConsoleHTTPIO

    @contextmanager
    def connect():
        with database._connection() as con:
            yield con
            con.commit()

    class Store:
        objects = {}

        def put_if_absent(self, path, data):
            self.objects.setdefault(path, data)

        def read(self, path):
            return self.objects[path]

    store = Store()
    monkeypatch.setattr(svc, "_store", lambda: store)
    samples = iter([str(1000 + i).zfill(7) for i in range(100)])
    monkeypatch.setattr(svc, "recognize_line_number", lambda settings, crop: next(samples))
    app.template_env.globals.update(console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS)
    app.routes = ConsoleRouteDispatcher()
    app._send_html = ConsoleHTTPIO._send_html.__get__(app)
    app.repository.connect = connect
    app._handle_isolated_original_page_request = lambda *a, **k: False
    app._active_original_page_proxy_disabled = lambda *a: False

    # Only the isolated loopback HTTP test server uses this synthetic identity.
    def login(handler):
        user = {"id": 1, "role": "admin", "access_permissions": ("line_waybills:view", "line_waybills:operate")}
        app._set_current_admin_user(handler, user)
        return user

    app._authenticated_user_from_request = login
    server = ConsoleHTTPServer(("127.0.0.1", 0), app._build_handler())
    Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"

    def route(req):
        path = urlsplit(req.request.url).path
        if path.startswith("/static/"):
            resource = CONSOLE_DIR / path[1:]
            if resource.is_file():
                return req.fulfill(path=resource)
            return req.fulfill(status=404)
        if path.startswith("/line-waybills") and path != "/line-waybills/camera":
            return req.continue_()
        return req.fulfill(status=400, json={"ok": False, "message": "演示环境通过照片导入"})

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.route("**/*", route)
            page.goto(origin + "/line-waybills")
            page.locator('[data-lw="scan"]').first.click()
            page.locator("#lw-scan [name=open_date]").fill("2026-12-18")
            for i in range(100):
                number = str(1000 + i).zfill(7)
                img = Image.new("RGB", (1440, 920), "#282828")
                draw = ImageDraw.Draw(img)
                draw.rectangle((80, 90, 1360, 850), fill="white")
                draw.text((1110, 116), number, fill="red", font_size=32)
                draw.text((180, 300), "DEMO " + str(i), fill="black", font_size=40)
                buffer = io.BytesIO()
                img.save(buffer, "JPEG", quality=90)
                page.locator("#lw-scan input[type=file]").set_input_files(
                    {"name": "paper.jpg", "mimeType": "image/jpeg", "buffer": buffer.getvalue()}
                )
                page.wait_for_function("n=>document.querySelector('#lw-scan [name=own_no]').value===n", arg=number)
                page.locator("#lw-scan [name=own_no]").press("Tab")
                page.wait_for_function(
                    "n=>!document.querySelector('#lw-scan').dataset.saving && document.querySelector('[data-recent]').textContent.includes(n+' ✓')",
                    arg=number,
                )
            assert len(store.objects) == 200
            with connect() as con, con.cursor() as cur:
                assert lines.listing(cur, {"start": "2026-12-18", "filter": "unscanned"})["total"] == 0
            assert not errors
            page.keyboard.press("Escape")
            page.get_by_text("记录", exact=True).first.click()
            page.locator("#lw-info h3").first.wait_for()
            assert "已存档" in page.locator("#lw-info").inner_text()
            browser.close()
        with connect() as con, con.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) n, COUNT(DISTINCT own_no) uniq FROM line_waybills WHERE open_date='2026-12-18'"
            )
            assert cur.fetchone() == {"n": 100, "uniq": 100}
            cur.execute(
                "SELECT COUNT(*) n FROM line_waybill_archives a "
                "JOIN line_waybills l ON a.line_id=l.id WHERE l.open_date='2026-12-18' "
                "AND archived_at IS NOT NULL AND original_data IS NULL AND scan_data IS NULL"
            )
            assert cur.fetchone()["n"] == 100
    finally:
        server.shutdown()
        server.server_close()


def test_cross_month_charge_review_and_no_repeated_income(local_only, database):
    from uuid import uuid4
    from shared.finance import FinanceActor, FinanceRepository, FinanceError
    from tests.test_finance_intake_mysql import online_source, batch, rows, submit
    from tests.test_finance_waybill_posting_mysql import waybills

    ledger = FinanceRepository(database._connection, book_id=1)
    actor = FinanceActor("7", "会计")
    make = waybills.__wrapped__(database)
    seed = next(make)
    try:
        seed("BY00990", open_date="2026-09-08", linked_platform="ronghui")
        seed("BY00991", open_date="2026-09-08")
        with database._connection() as con, con.cursor() as cur:
            cur.execute("UPDATE boyi_waybills SET linked_waybill_no='RH100' WHERE waybill_no='BY00990'")
            lines.save(
                cur,
                dict(
                    own_no="00000991",
                    boyi_no="BY00991",
                    open_date="2026-09-08",
                    revenue="20.00",
                    cost="1",
                    confirmed=True,
                ),
                "test",
            )
            with pytest.raises(LineError):
                lines.save(cur, dict(own_no="00000990", boyi_no="BY00990", open_date="2026-09-08"), "test")
            con.commit()
        online_source(ledger)
        submit(
            ledger,
            batch(
                rows(
                    ("a", "2026-10-01", "-10.50", "新扣款", {"waybill_no": "RH100"}),
                    ("b", "2026-10-02", "2.00", "退款", {"waybill_no": "RH100"}),
                    ("x", "2026-10-02", "-5.00", "其他", {"waybill_no": "OTHER"}),
                )
            ),
        )
        d = ledger.line_day_review("2026-09-08")
        assert len(d["rows"]) == 2 and d["revenue"] == "20.00" and d["cost_pending"] == 1
        order = next(r for r in d["rows"] if r["channel"] == "融辉")
        assert len(order["charges"]) == 2
        payload = dict(
            date=d["date"],
            id=order["id"],
            revision=0,
            fingerprint=order["fingerprint"],
            selected=[c["id"] for c in order["charges"]],
        )
        ledger.review_line_charges(payload, request_id=str(uuid4()), actor=actor)
        assert ledger.line_day_review("2026-09-08")["cost"] == "9.5000"
        with pytest.raises(FinanceError):
            ledger.review_line_charges(payload, request_id=str(uuid4()), actor=actor)
        with database._connection() as con, con.cursor() as cur:
            cur.execute("UPDATE finance_source_lines SET is_active=0 WHERE source_key='b'")
            con.commit()
        assert ledger.line_day_review("2026-09-08")["cost_pending"] == 1
    finally:
        list(make)
