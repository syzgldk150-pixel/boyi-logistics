"""Exercise the authenticated signature and receipt image routes without a station, real photos or network."""

import io
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from console.routes import waybills
from console.services import driver_delivery as desk
from console.services.auth import AuthServiceMixin
from console.services.http_io import ConsoleHTTPIO
from shared.identity_routes import console_permission

PID = "a" * 32
IMAGE_ROUTES = ("sign-thumb", "sign-photo", "receipt-thumb", "receipt-photo")
VIEWER = {"id": 1, "access_permissions": ["driver.delivery:view"]}


def jpeg(size=(640, 320), *, orientation=1):
    output = io.BytesIO()
    with Image.new("RGB", size, "red") as image:
        exif = image.getexif()
        exif[274] = orientation
        image.save(output, "JPEG", exif=exif)
    return output.getvalue()


@pytest.fixture
def station(monkeypatch):
    raw = jpeg(orientation=6)
    receipt = jpeg(size=(800, 400))
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE driver_proofs(id,tracking_number,driver_id,revision,state,sign_image,receipt_image);
            CREATE TABLE driver_tasks(tracking_number,driver_id,revision,proof_id);
        """)
        db.execute("INSERT INTO driver_tasks VALUES('sample',1,3,?)", (PID,))
        db.execute("INSERT INTO driver_proofs VALUES(?,'sample',1,3,'review',?,?)", (PID, raw, receipt))

        @contextmanager
        def connect():
            with closing(db.cursor()) as cur:
                def execute(sql, args):
                    cur.execute(sql.replace("%s", "?"), args)

                adapter = SimpleNamespace(execute=execute, fetchone=cur.fetchone)
                yield SimpleNamespace(cursor=lambda: nullcontext(adapter))

        app = ConsoleHTTPIO()
        app._is_super_admin_user = AuthServiceMixin._is_super_admin_user
        app.repository = SimpleNamespace(connect=Mock(side_effect=connect))

        def request(kind, pid=PID, *, user=VIEWER, command="GET", public=False):
            monkeypatch.setattr(desk, "current_admin_user", lambda: user)
            headers = {}
            handler = SimpleNamespace(command=command, headers={}, wfile=io.BytesIO(), send_response=Mock(),
                                      send_header=headers.__setitem__, end_headers=Mock())
            path = f"{desk.DESK}/{kind}/{pid}"
            if public:
                desk.handle(app, handler, f"{desk.PUBLIC}{kind}/{pid}", public=True)
            else:
                assert console_permission("GET", path) == "driver.delivery:view"
                route = waybills.handle_get if command == "GET" else waybills.handle_post
                assert route(app, handler, path, path, {})
            handler.send_response.assert_called_once()
            handler.end_headers.assert_called_once()
            assert headers["Cache-Control"] == "no-store"
            assert headers["X-Content-Type-Options"] == "nosniff"
            return handler.send_response.call_args.args[0], headers, handler.wfile.getvalue()

        yield SimpleNamespace(request=request, connect=app.repository.connect, raw=raw, receipt=receipt, db=db)


def test_sign_thumbnail_applies_orientation_and_full_photo_is_original(station):
    code, headers, body = station.request("sign-thumb")
    assert code == 200 and headers["Content-Type"] == "image/jpeg"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    with Image.open(io.BytesIO(body)) as thumb:
        assert thumb.format == "JPEG" and thumb.size == (80, 160)
        assert not thumb.getexif()
    code, headers, body = station.request("sign-photo", user={"id": 2, "role": "super_admin"})
    assert code == 200 and headers["Content-Type"] == "image/jpeg"
    assert body == station.raw


def test_receipt_thumbnail_and_original_are_distinct_from_signature(station):
    code, headers, body = station.request("receipt-thumb")
    assert code == 200 and headers["Content-Type"] == "image/jpeg"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    with Image.open(io.BytesIO(body)) as thumb:
        assert thumb.format == "JPEG" and thumb.size == (160, 80)
    code, headers, body = station.request("receipt-photo")
    assert code == 200 and headers["Content-Type"] == "image/jpeg"
    assert body == station.receipt and body != station.raw


def test_missing_receipt_does_not_fall_back_to_signature(station):
    station.db.execute("UPDATE driver_proofs SET receipt_image=NULL")
    for kind in ("receipt-thumb", "receipt-photo"):
        code, headers, body = station.request(kind)
        assert code == 404 and headers["Content-Type"].startswith("application/json")
        assert station.raw not in body
    assert station.request("sign-photo")[2] == station.raw


@pytest.mark.parametrize("kind", IMAGE_ROUTES)
def test_signed_in_desk_reader_and_exact_id_required(station, kind):
    for user in (None, dict(VIEWER, is_legacy_basic_auth=True), {"id": 2, "access_permissions": ["dispatch:view"]}):
        assert station.request(kind, user=user)[0] == 403
    assert station.request(kind, command="POST")[0] == 405
    assert station.request(kind, command="POST", public=True)[0] == 409
    for invalid in ("no", PID + "/bad", "g" * 32):
        assert station.request(kind, invalid)[0] == 409
    station.connect.assert_not_called()


@pytest.mark.parametrize("change", [
    "UPDATE driver_tasks SET proof_id=NULL",
    "UPDATE driver_tasks SET driver_id=2",
    "UPDATE driver_tasks SET revision=4",
    "UPDATE driver_tasks SET tracking_number='other'",
    "UPDATE driver_proofs SET state='retake'",
    "UPDATE driver_proofs SET state='unmatched'",
])
def test_unbound_or_stale_images_are_not_available(station, change):
    station.db.execute(change)
    for kind in IMAGE_ROUTES:
        code, headers, body = station.request(kind)
        assert code == 404 and headers["Content-Type"].startswith("application/json")
        assert station.raw not in body and station.receipt not in body


def test_corrupted_image_is_not_exposed(station):
    for invalid in (b"not-a-jpeg", station.raw[:120], jpeg((2401, 320))):
        station.db.execute("UPDATE driver_proofs SET sign_image=?,receipt_image=?", (invalid, invalid))
        for kind in IMAGE_ROUTES:
            code, headers, body = station.request(kind)
            assert code == 409 and headers["Content-Type"].startswith("application/json")
            assert invalid not in body
