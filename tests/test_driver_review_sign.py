"""Fictional proof images, a disposable MySQL socket and a simulated platform."""
import asyncio
import base64
import io
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from agent import driver_worker
from console.services import driver_delivery as desk
from shared.driver_dispatch import DriverError, read_proof_codes
from shared.identity_routes import console_permission
from tests.test_driver_dispatch import NO, PART, _paper, client, db as db, transaction


def _narrow_bars():
    z = pytest.importorskip("zxingcpp")
    sheet = Image.new("L", (720, 600), 255)
    symbol = Image.fromarray(z.write_barcode(z.BarcodeFormat.Code128, NO, width=920, height=168))
    sheet.paste(symbol.resize((190, 80), Image.Resampling.BICUBIC), (59, 282))
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=89)
    return out.getvalue()


def test_checksum_failure_is_recovered_without_modifying_the_photo():
    z = pytest.importorskip("zxingcpp")
    gray = Image.open(io.BytesIO(_narrow_bars())).convert("L")
    original = gray.tobytes()
    first = z.read_barcodes(gray, return_errors=True)
    assert first and all(not symbol.valid for symbol in first)
    assert read_proof_codes(gray) == {NO}
    assert gray.tobytes() == original


def test_conflicting_enlargements_cannot_select_the_desired_code(monkeypatch):
    z = pytest.importorskip("zxingcpp")
    scan = Mock(side_effect=[[], [SimpleNamespace(valid=True, text=NO)], [SimpleNamespace(valid=True, text=PART)]])
    monkeypatch.setattr(z, "read_barcodes", scan)
    codes = read_proof_codes(Image.new("L", (720, 600)))
    assert codes == {NO, PART}
    with pytest.raises(DriverError, match="多票"):
        desk.proof_identity(NO, "", codes)


def _upload(db, monkeypatch, *, sign=None, receipt=False):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        cur.execute("UPDATE driver_settings SET automatic=1")
        cur.execute("UPDATE driver_tasks SET details=%s WHERE tracking_number=%s",
                    (json.dumps(dict(receipt=receipt, receiptCode="HR000077" if receipt else "", pay=0, collect=0)), NO))
    pid = secrets.token_hex(16)
    image = sign or _narrow_bars()
    extra = _paper("HR000077") if receipt else None
    # Simulate an existing phone upload processed by the original single-scale decoder.
    with monkeypatch.context() as patch:
        patch.setattr(desk, "read_proof_codes", Mock(side_effect=[set(), {"HR000077"}]))
        result = call("proof", no=NO, version=2, id=pid, sign="data:image/jpeg;base64," + base64.b64encode(image).decode(),
                      receipt=extra, handover="本人入户")
    assert result["state"] == "review"
    with transaction(db) as cur:
        row = next(r for r in desk.dashboard(cur)["rows"] if r["no"] == NO)
        assert row["canReviewSign"] and row["reason"] == "条码待核"
    return dict(no=NO, version=2, proofId=pid, confirmed=True, total=2, receipt=receipt,
                photoVersion=desk._photo_version(pid, [image, base64.b64decode(extra.split(",")[1]) if extra else None]))


def _confirm(db, data):
    with transaction(db) as cur:
        return desk.admin(cur, "review-sign", data, "admin:7", False)


@pytest.mark.parametrize("receipt", [True, False])
def test_review_uses_current_original_and_reserves_exactly_once(db, monkeypatch, receipt):
    assert console_permission("POST", "/dispatch/drivers/review-sign") == "driver.delivery:operate"
    assert "review-sign" not in desk.ACTIONS
    data = _upload(db, monkeypatch, receipt=receipt)
    journal = Mock()
    run = partial(driver_worker.run_once, partial(transaction, db), journal, "sign")
    assert not asyncio.run(run())
    for change in ({"confirmed": False}, {"confirmed": 1}, {"proofId": "x"*32}, {"version": 1},
                   {"photoVersion": None}, {"total": 1}, {"receipt": not receipt}):
        with pytest.raises(DriverError):
            _confirm(db, {**data, **change})

    def confirm(_):
        try:
            return _confirm(db, data)["state"]
        except DriverError:
            return "blocked"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(confirm, range(2))) == ["blocked", "ready"]

    async def invoke(**kwargs):
        assert kwargs["operation"] == "driver-sign" and kwargs["actor_id"] == "admin:7"
        return {"result": await kwargs["handler"]()}

    def submit(job, *, strict_release):
        assert strict_release and job["verified_code"] and job["sign_image"] == _narrow_bars()
        driver_worker.tms.validate_photos(job, {"receiptCode": "HR000077" if receipt else ""})
        if not receipt:
            raise TimeoutError
        return dict(state="signed", signed=True, received=True, verified=True)

    journal.call_business = invoke
    external = Mock(side_effect=submit)
    monkeypatch.setattr(driver_worker.tms, "submit", external)
    assert asyncio.run(run())
    assert not asyncio.run(run())
    external.assert_called_once()
    with pytest.raises(DriverError):
        _confirm(db, data)
    with transaction(db) as cur:
        cur.execute("SELECT state FROM driver_proofs WHERE id=%s", (data["proofId"],))
        assert cur.fetchone()["state"] == ("signed" if receipt else "unknown")
        cur.execute("SELECT actor FROM driver_events WHERE action='review_sign'")
        assert list(cur.fetchall()) == [{"actor": "admin:7"}]


@pytest.mark.parametrize("invalid", ["no_code", "wrong_code", "mixed"])
def test_review_never_overrides_an_unverified_original(db, monkeypatch, invalid):
    codes = {"no_code": (), "wrong_code": (PART,), "mixed": (NO, PART)}[invalid]
    data = _upload(db, monkeypatch, sign=base64.b64decode(_paper(*codes).split(",")[1]))
    with pytest.raises(DriverError):
        _confirm(db, data)
    with transaction(db) as cur:
        cur.execute("SELECT state,verified_code FROM driver_proofs WHERE id=%s", (data["proofId"],))
        assert cur.fetchone() == {"state": "review", "verified_code": 0}


@pytest.mark.parametrize("change", [
    "UPDATE driver_settings SET automatic=0",
    "UPDATE driver_proofs SET state='unknown'",
    "UPDATE driver_proofs SET state='sending'",
    "UPDATE driver_proofs SET reason='条码待核、交付情况待核'",
    "UPDATE driver_proofs SET sign_digest=REPEAT('0',64)",
    "UPDATE driver_tasks SET details=JSON_SET(details,'$.pay',1)",
    "UPDATE driver_tasks SET details=JSON_REMOVE(details,'$.collect')",
    "UPDATE driver_tasks SET details=JSON_SET(details,'$.signed',TRUE)",
    "UPDATE driver_tasks SET claimed_day=DATE_SUB(claimed_day,INTERVAL 1 DAY)",
    "UPDATE driver_tasks SET partial_claim=1",
    "UPDATE driver_tasks SET issue='派送暂停'",
    "UPDATE driver_tasks SET driver_id=2",
    "UPDATE arrival_stat_items SET arrived_quantity=1",
])
def test_review_rechecks_conditions_after_preview(db, monkeypatch, change):
    data = _upload(db, monkeypatch)
    with transaction(db) as cur:
        cur.execute(change)
    with pytest.raises(DriverError):
        _confirm(db, data)
    with transaction(db) as cur:
        cur.execute("SELECT COUNT(*) n FROM driver_events WHERE action='review_sign'")
        assert not cur.fetchone()["n"]


def test_review_is_office_only_and_a_late_platform_signature_stops_upload(db, monkeypatch):
    from contextlib import contextmanager
    from pymysql.cursors import DictCursor

    data = _upload(db, monkeypatch)
    replies, accesses = [], []
    user = dict(id=7, access_permissions=["driver.delivery:view"])
    monkeypatch.setattr(desk, "current_admin_user", lambda: user)

    @contextmanager
    def connect():
        accesses.append(True)
        with db(cursorclass=DictCursor) as con:
            con.begin()
            yield con
            con.commit()

    app = SimpleNamespace(repository=SimpleNamespace(connect=connect), _is_super_admin_user=lambda u: False,
                          _send_json=lambda h, status, body: replies.append((status, body)),
                          _require_same_origin_write=lambda h: h.same_origin, _parse_json_body=lambda h: data)
    post = SimpleNamespace(command="POST", same_origin=True, headers={"Content-Length": "200", "Content-Type": "application/json"})
    desk.handle(app, post, desk.PUBLIC+"review-sign", public=True)
    assert replies.pop()[0] >= 400
    desk.handle(app, post, desk.DESK+"/review-sign")
    assert replies.pop()[0] >= 400 and not accesses
    user["access_permissions"] = ["driver.delivery:operate"]
    post.same_origin = False
    desk.handle(app, post, desk.DESK+"/review-sign")
    assert not replies and not accesses
    post.same_origin = True
    desk.handle(app, SimpleNamespace(command="GET"), desk.DESK+"/proof/"+data["proofId"])
    status, photos = replies.pop()
    assert status == 200 and photos["photoVersion"] == data["photoVersion"]
    desk.handle(app, post, desk.DESK+"/review-sign")
    assert replies.pop() == (200, {"no": NO, "state": "ready"})

    tms = driver_worker.tms
    monkeypatch.setattr(tms, "session", lambda: (object(), None))
    query = Mock(return_value=dict(signed=True, hold=False, pay=0, collect=0, receipt=False, quantity=2))
    monkeypatch.setattr(tms, "query", query)
    browser = Mock()
    monkeypatch.setattr(tms, "browser", browser)

    async def invoke(**kwargs):
        return {"result": await kwargs["handler"]()}

    run = partial(driver_worker.run_once, partial(transaction, db), SimpleNamespace(call_business=invoke), "sign")
    assert asyncio.run(run()) and not asyncio.run(run())
    query.assert_called_once()
    assert query.call_args.kwargs["strict_release"] is True
    browser.assert_not_called()
    with transaction(db) as cur:
        row = next(r for r in desk.dashboard(cur)["rows"] if r["no"] == NO)
        assert row["proofState"] == "review" and not row["canReviewSign"]
