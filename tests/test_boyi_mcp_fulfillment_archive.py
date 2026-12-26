"""Receipt archives: original bytes, separate namespace, durable journal and isolated test DB."""
import asyncio
from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from agent import driver_worker
from agent.boyi_mcp import ToolProblem, fulfillment as api, fulfillment_archive as archive
from agent.tms_runtime import driver_delivery as office
from shared.driver_dispatch import DriverError
from tests.test_receipt_nas_store import dav  # noqa: F401
from tests.test_boyi_mcp_delivery import PRINCIPAL, USER
from tests.test_boyi_mcp_printing import Journal, _direct
from tests.test_driver_dispatch import NO, _claimed_with_receipt, _paper, db  # noqa: F401

OPERATOR = replace(USER, console={"driver.delivery": "operate", "receipt.share": "operate"})


class _Store:
    def __init__(self):
        self.files = {}
        self.writes = 0
        self.lose_ack = False
        self.corrupt = False

    def exists(self, path):
        return path in self.files

    def read(self, path):
        return self.files[path]

    def put_if_absent(self, path, data):
        self.writes += 1
        if path in self.files:
            return False
        self.files[path] = b"corrupt" if self.corrupt else data
        if self.lose_ack:
            raise TimeoutError("不可回显")
        return True


def _call(tool, *, access=OPERATOR, store=None, db=None, journal=None, **data):
    arguments = {"platform": "ronghui", "waybill_no": NO, **data}
    return asyncio.run(api.execute(tool, arguments, connection_factory=db or object(), invocations=journal or object(),
                                   principal=PRINCIPAL, access=access, receipt_archive_store=store))


def test_no_automatic_grant_destination_or_client_payload():
    for user in (USER, replace(OPERATOR, console={"receipt.share": "operate"}),
                 replace(OPERATOR, agent={}), replace(OPERATOR, active=False)):
        for name in api.ARCHIVE_TOOLS:
            assert not api.allowed(user, name)
    viewer = replace(OPERATOR, console={"driver.delivery": "view", "receipt.share": "view"})
    assert api.allowed(viewer, api.ARCHIVE_INSPECT) and not api.allowed(viewer, api.ARCHIVE)
    with pytest.raises(ToolProblem):
        _call(api.ARCHIVE_INSPECT)
    for extra in ({"platform": "best"}, {"url": "example"}, {"path": "test"}, {"destination": "other"},
                  {"receipt_image": "unsafe"}, {"overwrite": True}, {"price": 0}, {"archive_ref": "0" * 64 + "\n"}):
        with pytest.raises(ToolProblem):
            _call(api.ARCHIVE, store=_Store(), **{"archive_ref": "a" * 64, **extra})


def test_mixed_normal_and_abnormal_scans_block_archive(monkeypatch):
    monkeypatch.setattr(office, "session", lambda: ("fixture", "profile"))
    facts = {"signed": True, "receipt": True, "abnormal_sign": {"reason": "破损"}}
    monkeypatch.setattr(office, "query", Mock(return_value=facts))
    monkeypatch.setattr(office, "validate_photos", Mock())
    with pytest.raises(DriverError, match="异常签收"):
        archive._confirmed(None, {"tracking_number": NO, "receipt_image": b"fixture"})
    office.validate_photos.assert_not_called()


@pytest.fixture
def signed(db, monkeypatch):  # noqa: F811
    driver = _claimed_with_receipt(db)
    driver("proof", id=uuid4().hex, no=NO, version=2, sign=_paper(NO), receipt=_paper("HR000077"),
           handover="本人入户")
    with driver_worker.transaction(db) as cur:
        cur.execute("""UPDATE driver_proofs SET state='signed',signed_at=NOW(),receipt_at=NOW()
                       WHERE tracking_number=%s""", (NO,))
        cur.execute("SELECT receipt_image FROM driver_proofs WHERE tracking_number=%s", (NO,))
        original = cur.fetchone()["receipt_image"]
    monkeypatch.setattr(office, "session", lambda: ("fixture", "profile"))
    monkeypatch.setattr(office, "query", Mock(return_value={"signed": True, "receipt": True, "receiptCode": "HR000077"}))
    monkeypatch.setattr(office, "_has_picture", Mock(return_value=True))
    return dict(db=db, store=_Store(), journal=_direct(Journal())), original


def test_archives_exact_original_once_and_rechecks_audit_and_nas(signed):
    params, original = signed
    store = params["store"]
    status = _call(api.ARCHIVE_INSPECT, **params)
    assert status["status"] == "ready" and status["archive_confirmed"] is False
    assert not store.files
    assert _call(api.ARCHIVE, archive_ref="f" * 64, **params)["status"] == "blocked"
    assert not store.files
    ref = status["archive_ref"]
    saved = _call(api.ARCHIVE, archive_ref=ref, **params)
    assert saved["status"] == "archived" and saved["executed"] and saved["archive_confirmed"]
    assert saved == _call(api.ARCHIVE_INSPECT, **params)
    assert saved == _call(api.ARCHIVE, archive_ref=ref, **params)
    assert _call(api.ARCHIVE, archive_ref="f" * 64, **params)["status"] == "blocked"
    assert store.writes == 1
    path, = store.files
    assert path.startswith("driver-verified/ronghui/") and store.files[path] == original
    assert path not in str(saved) and ref not in str(saved)
    with driver_worker.transaction(params["db"]) as cur:
        cur.execute("SELECT actor,detail FROM driver_events WHERE action='mcp_receipt_archive'")
        assert list(cur.fetchall()) == [{"actor": "mcp:17", "detail": ref}]
        cur.execute("UPDATE driver_events SET detail='invalid' WHERE action='mcp_receipt_archive'")
    assert _call(api.ARCHIVE_INSPECT, **params)["status"] == "unknown"
    with driver_worker.transaction(params["db"]) as cur:
        cur.execute("UPDATE driver_events SET detail=%s WHERE action='mcp_receipt_archive'", (ref,))
    store.files[path] = b"unrelated"
    assert _call(api.ARCHIVE_INSPECT, **params)["status"] == "unknown"
    del store.files[path]
    assert _call(api.ARCHIVE, archive_ref=ref, **params)["status"] == "unknown"
    assert store.writes == 1


@pytest.mark.parametrize("failure", ["ack", "corrupt", "missing_picture", "original_changed", "prior_file", "abnormal"])
def test_no_blind_retry_or_overwrite(signed, failure):
    params, _ = signed
    store = params["store"]
    ref = _call(api.ARCHIVE_INSPECT, **params)["archive_ref"]
    if failure == "ack":
        store.lose_ack = True
    if failure == "corrupt":
        store.corrupt = True
    if failure == "missing_picture":
        office._has_picture.return_value = False
    if failure == "abnormal":
        office.query.return_value["abnormal_sign"] = {"reason": "破损"}
    if failure == "original_changed":
        office.query.return_value["receiptCode"] = "HR000088"
    if failure == "prior_file":
        store.exists = lambda path: True
    for _ in range(2):
        result = _call(api.ARCHIVE, archive_ref=ref, **params)
        assert result["status"] == "unknown" and result["executed"] is None and not result["retry_allowed"]
        assert "不可回显" not in str(result)
    assert store.writes == (1 if failure in ("ack", "corrupt") else 0)
    with driver_worker.transaction(params["db"]) as cur:
        cur.execute("SELECT COUNT(*) n FROM driver_events WHERE action='mcp_receipt_archive'")
        assert cur.fetchone()["n"] == 0


def test_inspection_reports_gaps_without_archiving(signed):
    params, _ = signed
    office._has_picture.side_effect = [True, False]
    assert _call(api.ARCHIVE_INSPECT, **params)["missing"] == ["platform_confirmation"]
    with driver_worker.transaction(params["db"]) as cur:
        cur.execute("UPDATE driver_proofs SET receipt_at=NULL WHERE tracking_number=%s", (NO,))
    assert _call(api.ARCHIVE_INSPECT, **params)["missing"] == ["receipt_confirmation"]
    assert not params["store"].files and not params["journal"].repository.by_id


def test_archive_uses_real_webdav_paths_and_conditional_create(signed, dav, monkeypatch):  # noqa: F811
    import base64
    import secrets

    from shared.receipt_nas_store import ReceiptNasStore
    from tests import test_receipt_nas_store as fixture

    # Isolated loopback server. No environment or configured NAS is consulted.
    value = secrets.token_hex(20)
    monkeypatch.setattr(fixture, "AUTH", "Basic " + base64.b64encode(("local:" + value).encode()).decode())
    params, original = signed
    params["store"] = ReceiptNasStore(dav, "local", value)
    ref = _call(api.ARCHIVE_INSPECT, **params)["archive_ref"]
    for _ in range(2):
        assert _call(api.ARCHIVE, archive_ref=ref, **params)["status"] == "archived"
    path, = fixture._Dav.files
    assert path.startswith("/dav/driver-verified/ronghui/") and fixture._Dav.files[path] == original
    assert fixture._Dav.log.count(("PUT", path)) == 1
    assert fixture._Dav.log.count(("GET", path)) >= 2
