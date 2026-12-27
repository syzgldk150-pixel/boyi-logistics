"""Bounded single-file transport for authenticated accounting and receipt requests."""
from __future__ import annotations

import hashlib
import json
import os
from urllib.parse import quote, unquote

from shared.receipt_nas_store import NasStoreError, ReceiptNasStore, MAX_IMAGE_BYTES
from shared.receipt_share_settings import load_share_settings


class UploadError(ValueError):
    pass


def read_upload(app, handler):
    """Metadata is separate from the raw bytes. No multipart overhead or base64 expansion."""
    headers = handler.headers
    try:
        size = int(headers.get("Content-Length", "0"))
        raw = headers.get("X-Document-Metadata", "")
        if (headers.get("Transfer-Encoding") or len(raw) > 8192 or
                headers.get("Content-Type", "").split(";")[0] != "application/octet-stream"):
            raise ValueError
        meta = json.loads(unquote(raw, errors="strict"))
        if not isinstance(meta, dict):
            raise ValueError
        request_id = app._normalize_browser_request_uuid(meta.pop("request_id", None))
        if not request_id or request_id != app._normalize_browser_request_uuid(headers.get("X-Browser-Request-UUID")):
            raise ValueError
    except (ValueError, TypeError, RecursionError):
        handler.close_connection = True
        raise UploadError("文件请求无效，请重新选择文件。") from None
    if not 0 < size <= MAX_IMAGE_BYTES:
        handler.close_connection = True
        raise UploadError("单个文件需大于 0 且不超过 20 MB。")
    payload = handler.rfile.read(size)
    if len(payload) != size:
        handler.close_connection = True
        raise UploadError("传输中断，请重新上传。")
    return meta, payload, request_id


def _folder(path):
    # Match complete directory segments, including configurations ending in a slash.
    path = path.rstrip("/")
    if not path.startswith("/") or any(part in {"", ".", ".."} or "\\" in part for part in path[1:].split("/")):
        raise NasStoreError("NAS_CONFIG_INVALID", "存储目录未正确配置，请检查隔离目录。")
    return path


def archive_store(*, finance: bool):
    settings = load_share_settings() or {}
    folder = _folder(settings.get("RECEIPT_NAS_FOLDER") or "/团队文件-物流共享资料/回单归档")
    if finance:
        private = _folder(settings.get("FINANCE_NAS_FOLDER") or "/团队文件-物流共享资料/财务凭证")
        line = _folder(os.getenv("LINE_WAYBILL_NAS_FOLDER") or settings.get("LINE_WAYBILL_NAS_FOLDER")
                       or "/团队文件-物流共享资料/专线运单")
        for other in (folder, line):
            a, b = ((path + "/").casefold() for path in (private, other))
            if a.startswith(b) or b.startswith(a):
                raise NasStoreError("NAS_CONFIG_INVALID", "财务目录必须与客户共享、专线目录隔离。")
        folder = private
    return ReceiptNasStore(str(settings.get("RECEIPT_NAS_URL") or "").rstrip("/") + quote(folder, safe="/"),
                           settings.get("RECEIPT_NAS_RW_USER"), settings.get("RECEIPT_NAS_RW_PASS"))


def read_checked(store, path, digest, size):
    data = store.read(path)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise NasStoreError("ARCHIVE_MISMATCH", "文件校验失败。")
    return data


def save_checked(store, path, data, digest):
    store.put_if_absent(path, data)
    read_checked(store, path, digest, len(data))
