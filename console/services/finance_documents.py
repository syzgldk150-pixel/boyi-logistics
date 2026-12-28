"""Authenticated, book-scoped upload and read operations for voucher evidence."""
from __future__ import annotations

import base64
import hashlib
from http import HTTPStatus
import io
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

from PIL import Image

from console.app_support import current_admin_user
from console.services.document_upload import UploadError, archive_store, read_checked, read_upload, save_checked
from shared.finance import FinanceError, FinanceValidationError
from shared.identity_routes import console_permission
from shared.receipt_nas_store import NasStoreError

_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "application/pdf": "pdf"}


def _image_type(data):
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as im:
            if im.width * im.height > 32000000 or getattr(im, "n_frames", 1) != 1:
                raise ValueError
            kind = im.format
            im.verify()
        with Image.open(io.BytesIO(data), formats=(kind,)) as im:
            im.load()
        return "image/jpeg" if kind == "JPEG" else "image/png"
    except (Image.DecompressionBombError, OSError, ValueError, SyntaxError, OverflowError):
        raise FinanceValidationError("请上传可打开的单张 JPG 或 PNG 图片，最多 3200 万像素。") from None


def _document_details(data):
    if not data.startswith(b"%PDF-"):
        return _image_type(data), 1
    checker = Path(__file__).with_name("finance_pdf_check.py")
    try:
        process = subprocess.run(
            [sys.executable, "-I", "-B", str(checker)], input=data, timeout=6,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise FinanceValidationError("PDF 校验未完成，请拆分文件后重试。") from None
    if process.returncode:
        raise FinanceValidationError("请使用可读取、无加密、无交互内容的扫描版 PDF，最多 100 页。")
    if not re.fullmatch(rb"(?:[1-9][0-9]?|100)", process.stdout.strip()):
        raise FinanceValidationError("PDF 页数校验失败。")
    return "application/pdf", int(process.stdout.strip())


def _document_type(data):
    return _document_details(data)[0]


def _file_name(value, mime):
    if not isinstance(value, str):
        raise FinanceValidationError("缺少文件名。")
    name = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", re.split(r"[/\\]", value)[-1])
    stem = name.rsplit(".", 1)[0].strip(" .")[:170] or "原件"
    return f"{stem}.{_EXTENSIONS[mime]}"


def _path(ledger, vid, digest, mime):
    return f"book-{ledger.book_id}/voucher-{vid}/{digest}.{_EXTENSIONS[mime]}"


def _scan_path(ledger, digest, mime):
    return f"book-{ledger.book_id}/scans/{digest}.{_EXTENSIONS[mime]}"


def _access(app, handler):
    user = getattr(handler, "current_admin_user", None) or current_admin_user() or {}
    permissions = user.get("access_permissions") or ()
    admin = app._is_super_admin_user(user)
    return (admin or console_permission("GET", "/line-waybills") in permissions,
            admin or "finance:operate" in permissions)


def list_documents(app, handler, ledger, vid):
    allow_lines, operate = _access(app, handler)
    info = ledger.voucher_documents(vid, allow_lines=allow_lines)
    if not operate:
        info.update(can_upload=False, can_rebind=False, read_only_reason="当前账号仅可查阅。")
    return info


def upload(app, handler, ledger, vid):
    if not _access(app, handler)[1]:
        raise FinanceError("FINANCE_FORBIDDEN", "当前账号仅可查阅。", http_status=403)
    try:
        meta, data, request_id = read_upload(app, handler)
    except UploadError as exc:
        raise FinanceValidationError(str(exc)) from None
    if set(meta) - {"expected_revision", "line_no", "file_name"}:
        raise FinanceValidationError("原件请求包含未知字段。")
    ledger.check_document_upload(vid, meta.get("expected_revision"), meta.get("line_no"))
    mime = _document_type(data)
    digest = hashlib.sha256(data).hexdigest()
    path = _path(ledger, vid, digest, mime)
    metadata = dict(meta, file_name=_file_name(meta.get("file_name"), mime), content_sha256=digest,
                    file_size=len(data), mime_type=mime, nas_path=path)
    try:
        save_checked(archive_store(finance=True), path, data, digest)
    except NasStoreError:
        raise FinanceError("SCAN_STORE_FAILED", "原件写入或回读校验失败，未挂入凭证。请重试或联系管理员。", http_status=502) from None
    return ledger.attach_document(vid, metadata, actor=ledger.principal, request_id=request_id)


def _source_bytes(app, item):
    if item.get("line_file"):
        from console import line_waybills as lines
        from console.services.line_waybills import _store
        try:
            return lines.retrieve(app.repository, *item["line_file"], _store)
        except (lines.LineError, NasStoreError):
            raise FinanceError("SCAN_SOURCE_FAILED", "专线原件读取或校验失败，请在专线运单中核对。", http_status=502) from None
    raw = item.get("content")
    if isinstance(raw, str) and raw.startswith(("data:image/jpeg;base64,", "data:image/png;base64,")):
        try:
            return base64.b64decode(raw.split(",", 1)[1], validate=True)
        except ValueError:
            pass
    raise FinanceValidationError("来源凭据格式异常，请在原业务中核对。")


def send_document(app, handler, ledger, vid, key):
    allow_lines, _ = _access(app, handler)
    item = ledger.voucher_document_file(vid, key, allow_lines=allow_lines)
    send_file(app,handler,ledger,item,vid=vid)


def send_file(app,handler,ledger,item,*,vid=None):
    if "nas_path" in item:
        mime, name = item["mime_type"], item["file_name"]
        digest = item["content_sha256"]
        expected = _scan_path(ledger,digest,mime) if vid is None or item.get("from_inbox") else _path(ledger,vid,digest,mime)
        if not re.fullmatch("[0-9a-f]{64}", digest) or item["nas_path"] != expected:
            raise FinanceError("SCAN_INVALID", "原件标识与凭证不一致，请联系管理员。")
        try:
            data = read_checked(archive_store(finance=True), item["nas_path"], digest, item["file_size"])
        except NasStoreError:
            raise FinanceError("SCAN_READ_FAILED", "原件读取或校验失败，请稍后重试。", http_status=502) from None
    else:
        data = _source_bytes(app, item)
        mime = _image_type(data)
        name = _file_name(item["label"], mime)
    mode = "attachment" if mime == "application/pdf" else "inline"
    app._send_bytes(handler, HTTPStatus.OK, data, mime, cache_control="private, no-store", extra_headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'",
        "Content-Disposition": f"{mode}; filename*=UTF-8''{quote(name, safe='')}",
    })
