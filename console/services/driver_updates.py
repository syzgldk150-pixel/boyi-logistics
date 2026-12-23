"""Read-only Android releases for authenticated drivers, independent of web deployment slots."""

import hashlib
import json
import os
import re
import shutil
import stat
from http import HTTPStatus
from pathlib import Path

from shared.driver_dispatch import check

UPDATE_ACTIONS = {"app-update", "app-download"}
_FIELDS = {"packageName", "versionCode", "versionName", "size", "sha256", "notes"}
_MAX_APK = 64 * 1024 * 1024
_CHUNK = 128 * 1024


def _open_regular(path):
    # No symlinks or blocking special files in the private publication directory.
    return open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK))


def _file_size(stream):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular file")
    return info.st_size


def _current(root):
    try:
        manifest = _open_regular(root / "current.json")
    except FileNotFoundError:
        return None
    with manifest:
        if _file_size(manifest) > 16384:
            raise ValueError("oversized release manifest")
        data = json.loads(manifest.read(16385).decode("utf-8"))
    if not (
        isinstance(data, dict)
        and data.keys() == _FIELDS
        and data["packageName"] == "cn.boyi.driver"
        and type(data["versionCode"]) is int and 16 <= data["versionCode"] <= 2_100_000_000
        and type(data["size"]) is int and 1 <= data["size"] <= _MAX_APK
        and isinstance(data["versionName"], str) and len(data["versionName"]) <= 32
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", data["versionName"])
        and isinstance(data["sha256"], str) and re.fullmatch("[a-f0-9]{64}", data["sha256"])
        and isinstance(data["notes"], str) and len(data["notes"]) <= 300
    ):
        raise ValueError("invalid release manifest")
    data["notes"].encode("utf-8")  # Reject malformed Unicode before sending headers.
    return data


def _stream_apk(handler, apk, release):
    # An interrupted binary response must stay truncated, never append a JSON error.
    try:
        handler.send_response(HTTPStatus.OK)
        handler.send_header("Content-Type", "application/vnd.android.package-archive")
        handler.send_header("Content-Length", str(release["size"]))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        shutil.copyfileobj(apk, handler.wfile, length=_CHUNK)
    except OSError:
        handler.close_connection = True


def serve_update(app, handler, action, data):
    download = action == "app-download"
    if download:
        check(
            data.keys() == {"versionCode", "sha256"} and type(data["versionCode"]) is int,
            "请重新检查更新后再下载",
        )
    else:
        check(not data, "检查更新无需额外参数")
    root = Path.home() / ".boyi-driver-updates"
    try:
        release = _current(root)
        if download and (not release or any(release[key] != value for key, value in data.items())):
            return app._send_json(handler, HTTPStatus.CONFLICT, {"error": "发布版本已变化，请重新检查更新"})
        if release:
            # The filename always comes from the validated local manifest, never from the request.
            with _open_regular(root / (release["sha256"] + ".apk")) as apk:
                if _file_size(apk) != release["size"]:
                    raise ValueError("APK size mismatch")
                if download:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: apk.read(_CHUNK), b""):
                        digest.update(chunk)
                    if digest.hexdigest() != release["sha256"]:
                        raise ValueError("APK digest mismatch")
                    if _current(root) != release:
                        return app._send_json(handler, HTTPStatus.CONFLICT, {"error": "发布版本已变化，请重新检查更新"})
                    apk.seek(0)
                    return _stream_apk(handler, apk, release)
    except (OSError, ValueError, RecursionError):
        return app._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE, {"error": "司机安装包读取或校验失败，请联系办公室"})
    app._send_json(handler, HTTPStatus.OK, {"release": release})
