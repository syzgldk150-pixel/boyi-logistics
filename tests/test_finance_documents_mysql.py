"""Regression checks for voucher images. Uses only the migrated disposable finance database."""
import os
from uuid import uuid4

import pytest

from shared.finance import FinanceActor, FinanceError
from tests.test_finance_books_mysql import ADMIN, first, new, place, save
from tests.test_finance_gl_mysql import database, require_loopback, voucher  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def draft(repo):
    return save(repo.create_draft, dict(voucher(("1001", "15", ""), ("500101", "", "15")), attachment_count=3))


def attachment(v, tag="a", number=None):
    return {"expected_revision": v["revision"], "line_no": number, "file_name": "回执.png",
            "content_sha256": tag * 64, "file_size": 123, "mime_type": "image/png",
            "nas_path": f"book-1/voucher-{v['id']}/{tag}.png"}


def test_rebuild_rebind_and_audit(database):  # noqa: F811
    a, b = new(database), new(database)
    v = draft(a)
    vid = v["id"]
    rid = str(uuid4())
    one = attachment(v, "a", 1)
    scan = a.attach_document(vid, one, request_id=rid, actor=ADMIN)
    assert a.attach_document(vid, one, request_id=rid, actor=ADMIN) == scan
    assert save(a.attach_document, vid, one)["duplicate"]
    with pytest.raises(FinanceError, match="已存在"):
        save(a.attach_document, vid, dict(one, line_no=None))
    with pytest.raises(FinanceError, match="分录"):
        a.check_document_upload(vid, v["revision"], 3)
    save(a.attach_document, vid, attachment(v, "b"))
    assert a.get_voucher(vid) == v
    docs = a.voucher_documents(vid)
    assert docs["paper_count"] == 3 and len(docs["scans"]) == 2
    assert not docs["scans"][0]["needs_review"]
    assert "nas_path" not in str(docs) and "content_sha256" not in str(docs)
    assert a.list_vouchers(month="2026-10", with_lines=True)[0]["scan_count"] == 2
    key = "scan-" + str(scan["id"])
    assert a.voucher_document_file(vid, key)["nas_path"] == one["nas_path"]
    for wrong, other in ((b, vid), (a, draft(a)["id"])):
        with pytest.raises(FinanceError):
            wrong.voucher_document_file(other, key)
    changed = save(a.update_draft, vid, dict(voucher(("500101", "", "15"), ("1001", "15", "")),
                                            attachment_count=3, expected_revision=v["revision"]))
    with pytest.raises(FinanceError, match="已变更"):
        save(a.attach_document, vid, attachment(v, "c"))
    docs = a.voucher_documents(vid)
    assert docs["scans"][0]["needs_review"] and not docs["scans"][1]["needs_review"]
    assert docs["scans"][0]["previous"]["account_code"] == "1001"
    move = {"scan_id": scan["id"], "scan_revision": 1, "expected_revision": changed["revision"], "line_no": 2}
    with pytest.raises(FinanceError, match="原件"):
        save(a.rebind_document, vid, dict(move, nas_path="invalid"))
    save(a.rebind_document, vid, move)
    with pytest.raises(FinanceError, match="已变更"):
        save(a.rebind_document, vid, move)
    assert not a.voucher_documents(vid)["scans"][0]["needs_review"]
    save(a.submit_voucher, vid, {"expected_revision": changed["revision"]})
    save(a.review_vouchers, {"action": "review", "ids": [vid]})
    reviewed = a.get_voucher(vid)
    assert reviewed["reviewed_at"] and not a.voucher_documents(vid)["can_rebind"]
    save(a.attach_document, vid, attachment(reviewed, "d"))
    assert a.get_voucher(vid) == reviewed
    with pytest.raises(FinanceError, match="已审核"):
        save(a.rebind_document, vid, dict(move, expected_revision=reviewed["revision"], scan_revision=2))
    with a._transaction(write=True) as c:
        c.execute("UPDATE finance_periods SET status='closed' WHERE period_month='2026-10'")
    assert not a.voucher_documents(vid)["can_upload"]
    with pytest.raises(FinanceError, match="结账"):
        save(a.attach_document, vid, attachment(reviewed, "e"))


def test_cash_sources_and_permissions(database):  # noqa: F811
    a = new(database)
    original = "data:image/png;base64,YWJj"
    category = first(a, "finance_cash_categories", "name='收运费'")
    party = first(a, "finance_parties", "name='寄付散客'")
    for num in (1, 2):
        save(a.save_registration, {"entry": {"posting_date": "2026-01-02", "account_code": "1001",
             "amount": "150", "direction": "in", "category_id": category, "party_id": party,
             "summary": f"收运费{num}", "waybill_no": f"000{num}"}, "attachment": original})
    rows = a.cash_registrations("2026-01")
    merged = place(a, "cash", rows, merge=True)[0]
    vid = save(a.commit_import, dict(merged, merge=True))["id"]
    info = a.voucher_documents(vid)
    assert [x["lines"] for x in info["sources"]] == [[1, 2], [3, 4]]
    key = info["sources"][0]["key"]
    assert original not in str(info) and a.voucher_document_file(vid, key)["content"] == original
    with a._transaction(write=True) as c:
        c.execute("UPDATE finance_cash_registrations SET revision=revision+1")
        c.execute("INSERT INTO finance_book_members(book_id,user_id,role_code) VALUES(%s,42,'reader')", (a.book_id,))
    reader = a.for_book(a.book_id, FinanceActor("42", "只读"))
    assert not reader.voucher_documents(vid)["can_upload"]
    assert reader.voucher_documents(vid)["sources"][0]["issue"]
    with pytest.raises(FinanceError):
        reader.voucher_document_file(vid, key)
    with pytest.raises(FinanceError):
        reader.check_document_upload(vid, info["revision"], 1)
    with a._transaction(write=True) as c:
        c.execute("DELETE FROM finance_book_members WHERE book_id=%s AND user_id=42", (a.book_id,))
    with pytest.raises(FinanceError):
        reader.voucher_documents(vid)
    save(a.manage_book, {"action": "archive", "id": a.book_id, "revision": 1})
    assert not a.voucher_documents(vid)["can_upload"]
    with pytest.raises(FinanceError):
        a.check_document_upload(vid, info["revision"], 1)


def test_original_http_upload_download_and_tamper(database, monkeypatch):  # noqa: F811
    import io
    import json
    import threading
    from urllib.error import HTTPError
    from urllib.parse import quote
    from urllib.request import Request, urlopen

    from PIL import Image

    from console.app import ConsoleHTTPServer, LocalDocFlowApp
    from console.routes import finance
    from console.services import finance_documents
    from shared.finance import FinanceRepository

    repo = new(database)
    v = draft(repo)
    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app._finance_ledger_repository = FinanceRepository(database._connection)
    app.routes = finance
    with repo._transaction(global_access=True) as c:
        c.execute("INSERT INTO finance_book_members(book_id,user_id,role_code) VALUES(%s,9,'accountant'),(%s,11,'reader')",
                  (repo.book_id, repo.book_id))

    class Store:
        blobs = {}

        def put_if_absent(self, k, data):
            self.blobs.setdefault(k, data)

        def read(self, k):
            return self.blobs[k]

    def authenticate(handler):
        user = {"id": int(handler.headers["X-Test-Id"]), "access_permissions": ["finance:view", "finance:operate"]}
        app._set_current_admin_user(handler, user)
        return user

    app._authenticated_user_from_request = authenticate
    monkeypatch.setattr(finance_documents, "archive_store", lambda *, finance: Store() if finance else None)
    buf = io.BytesIO()
    Image.new("RGB", (8, 10)).save(buf, "PNG")
    content = buf.getvalue()
    with ConsoleHTTPServer(("127.0.0.1", 0), app._build_handler()) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def call(action, *, payload=None, uid=9):
            rid = str(uuid4())
            headers = {"X-Test-Id": str(uid), "Origin": base, "X-Finance-Book": str(repo.book_id)}
            if payload is not None:
                meta = {"file_name": "回执.png", "request_id": rid, "line_no": 1, "expected_revision": v["revision"]}
                headers.update({"Content-Type": "application/octet-stream", "X-Document-Metadata": quote(json.dumps(meta)),
                                "X-Browser-Request-UUID": rid})
            url = f"{base}/finance/vouchers/{v['id']}/{action}"
            with urlopen(Request(url, data=payload, headers=headers), timeout=8) as response:
                if response.headers["Content-Type"] == "image/png":
                    assert "no-store" in response.headers["Cache-Control"]
                    return response.read()
                return json.load(response)["data"]

        try:
            with pytest.raises(HTTPError) as error:
                call("upload", payload=content, uid=11)
            assert error.value.code == 403 and not Store.blobs
            with pytest.raises(HTTPError) as error:
                call("upload", payload=b"<html>")
            assert error.value.code == 400 and not Store.blobs
            result = call("upload", payload=content)
            assert call("upload", payload=content)["duplicate"] and len(Store.blobs) == 1
            path = next(iter(Store.blobs))
            assert path.startswith(f"book-{repo.book_id}/voucher-{v['id']}/")
            info = call("documents", uid=11)
            assert not info["can_upload"] and info["scans"][0]["id"] == result["id"]
            assert "nas_path" not in str(info)
            key = f"document?key=scan-{result['id']}"
            assert call(key, uid=11) == content
            Store.blobs[path] = b"damaged"
            with pytest.raises(HTTPError) as error:
                call(key)
            assert error.value.code == 502
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_line_evidence_requires_confirmed_source_and_line_permission(database):  # noqa: F811
    from shared.finance.business import register

    r = new(database)
    number = "LINE-" + uuid4().hex[:12]
    with r._transaction(write=True) as c:
        c.execute("INSERT INTO line_waybills(own_no,open_date,revenue,cost) VALUES(%s,'2026-10-18',100,13)", (number,))
        lid = c.lastrowid
        c.execute("INSERT INTO line_waybill_archives(line_id,folder,original_hash,scan_hash,actor) "
                  "VALUES(%s,'synthetic',%s,%s,'test')", (lid, uuid4().hex * 2, uuid4().hex * 2))
        c.execute("SELECT id,own_no,boyi_id,open_date,destination,company,downstream,arrival,revenue,cost,voucher_id "
                  "FROM line_waybills WHERE id=%s", (lid,))
        oid = register(c, dict(c.fetchone(), origin="line", channel="line"), ADMIN, r.book_id)["id"]
    save(r.save_business, "confirm", {"id": oid, "revision": 1, "revenue": "100"})
    part = place(r, "revenue", r.daily_orders("2026-10"))[0]
    vid = save(r.commit_import, part)["id"]
    assert r.voucher_documents(vid)["sources"] == []
    files = r.voucher_documents(vid, allow_lines=True)["sources"]
    assert len(files) == 2 and all(x["available"] and x["lines"] == [1, 2] for x in files)
    for ref, variant in zip(files, ("original", "scan"), strict=True):
        assert r.voucher_document_file(vid, ref["key"], allow_lines=True)["line_file"] == (lid, variant)
        with pytest.raises(FinanceError):
            r.voucher_document_file(vid, ref["key"])
        with pytest.raises(FinanceError):
            new(database).voucher_document_file(vid, ref["key"], allow_lines=True)
