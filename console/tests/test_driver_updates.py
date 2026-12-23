"""Device-only update endpoints against a temporary, synthetic publication directory."""

import hashlib
import io
import json
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from console.services import driver_updates
from console.services.driver_delivery import PUBLIC, handle
from console.services.http_io import ConsoleHTTPIO

APK = b"synthetic Android package" * 16000
SHA = hashlib.sha256(APK).hexdigest()
RELEASE = {
    "packageName": "cn.boyi.driver",
    "versionCode": 16,
    "versionName": "2.3.6",
    "size": len(APK),
    "sha256": SHA,
    "notes": "示例更新",
}
DOWNLOAD = {"versionCode": 16, "sha256": SHA}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(driver_updates, "Path", SimpleNamespace(home=lambda: tmp_path))
    return tmp_path / ".boyi-driver-updates"


def publish(root, **changes):
    root.mkdir(exist_ok=True)
    (root / "current.json").write_text(json.dumps({**RELEASE, **changes}), encoding="utf-8")
    (root / f"{SHA}.apk").write_bytes(APK)


def request(op="app-update", data=None, *, authenticated=True, active=True, method="POST", origin=False, output=None):
    # Use the real device login branch, but no database or real device is involved.
    cur = Mock()
    cur.fetchone.return_value = {"id": 1, "name": "示例司机"} if active else None
    in_transaction = False

    @contextmanager
    def connect():
        nonlocal in_transaction
        in_transaction = True
        try:
            yield SimpleNamespace(cursor=lambda: nullcontext(cur))
        finally:
            in_transaction = False

    def start_response(code):
        assert not in_transaction
        responses.append(code)

    responses = []
    headers = {}
    body = json.dumps(data if data is not None else {}).encode()
    app = ConsoleHTTPIO()
    app.repository = SimpleNamespace(connect=connect)
    handler = SimpleNamespace(
        command=method, rfile=io.BytesIO(body), wfile=output or io.BytesIO(), close_connection=False,
        send_response=start_response, send_header=headers.__setitem__, end_headers=lambda: None,
        headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
    )
    if authenticated:
        handler.headers["Authorization"] = "Bearer " + "a" * 43
    if origin:
        handler.headers["Origin"] = "https://example.invalid"
    handle(app, handler, PUBLIC + op, public=True)
    assert len(responses) == 1 and headers["Cache-Control"] == "no-store"
    if output is not None:
        return handler
    payload = handler.wfile.getvalue()
    assert int(headers["Content-Length"]) == len(payload)
    if headers["Content-Type"].startswith("application/json"):
        payload = json.loads(payload)
    return responses[0], payload, headers


@pytest.mark.parametrize("op,data", [("app-update", {}), ("app-download", DOWNLOAD)])
def test_only_active_devices_can_use_updates(root, op, data):
    publish(root)
    assert request(op, data, authenticated=False)[0] == 401
    assert request(op, data, active=False)[0] == 401
    assert request(op, data, method="GET")[0] == 409
    assert request(op, data, origin=True)[0] == 409


def test_requires_a_published_matching_version(root):
    assert request()[:2] == (200, {"release": None})
    assert not root.exists()
    assert request("app-download", DOWNLOAD)[0] == 409
    publish(root)
    assert request()[:2] == (200, {"release": RELEASE})
    status, data, headers = request("app-download", DOWNLOAD)
    assert status == 200 and data == APK
    assert headers["Content-Type"] == "application/vnd.android.package-archive"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert request(data={"path": "file.apk"})[0] == 409
    for change in ({"versionCode": 16.0}, {"versionCode": 15}, {"sha256": "../file"}, {"file": "x.apk"}):
        assert request("app-download", dict(DOWNLOAD, **change))[0] == 409
    publish(root, versionCode=17, versionName="2.3.7")
    assert request("app-download", DOWNLOAD)[0] == 409


@pytest.mark.parametrize("changes", [
    {"packageName": "other.app"}, {"versionCode": True}, {"versionCode": 15}, {"versionCode": 2_100_000_001},
    {"versionName": "2.3"}, {"versionName": "1" * 29 + ".1.1"}, {"size": 0}, {"size": None}, {"size": 64 * 1024**2 + 1}, {"size": len(APK) - 1},
    {"notes": "字" * 301}, {"sha256": "../current"}, {"url": "https://example.invalid"},
])
def test_rejects_malformed_manifest(root, changes):
    publish(root, **changes)
    for op, data in (("app-update", {}), ("app-download", DOWNLOAD)):
        status, result, _ = request(op, data)
        assert status == 503 and "error" in result and "release" not in result


def test_missing_files_symlinks_and_same_size_corruption(root):
    publish(root)
    path = root / f"{SHA}.apk"
    path.unlink()
    assert request()[0] == 503
    other = root.parent / "other.apk"
    other.write_bytes(APK)
    path.symlink_to(other)
    assert request()[0] == 503
    path.unlink()
    path.write_bytes(b"!" * len(APK))
    assert request("app-download", DOWNLOAD)[0] == 503
    (root / "current.json").write_text("{", encoding="utf-8")
    assert request()[0] == 503


def test_inflight_replacement_and_interrupted_download(root, monkeypatch):
    publish(root)
    current = driver_updates._current

    def replace_after_read(directory):
        original = current(directory)
        publish(root, versionCode=17, versionName="2.3.7")
        return original

    with monkeypatch.context() as changes:
        changes.setattr(driver_updates, "_current", replace_after_read)
        assert request("app-download", DOWNLOAD)[0] == 409

    publish(root)
    sink = Mock()
    sink.write.side_effect = BrokenPipeError()
    assert request("app-download", DOWNLOAD, output=sink).close_connection
    sink.write.assert_called_once()
