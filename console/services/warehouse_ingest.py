"""Opt-in machine endpoint. Never parses browser cookies or passes raw media to Agent."""
from __future__ import annotations

from datetime import datetime
import hmac
import re
import time

from shared.warehouse_contract import LOCAL, sync_signature
from shared.warehouse_store import MAX_BODY, EventConflict, accept_events, parse_batch


def _header(handler, name: str) -> str:
    values = handler.headers.get_all(name, []) if hasattr(handler.headers, "get_all") else [handler.headers.get(name)]
    return str(values[0] or "") if len(values) == 1 else ""


def sync_events(app, handler):
    def reject(status, message):
        handler.close_connection = True
        return app._send_json(handler, status, {"ok": False, "message": message})

    key = app.settings.warehouse_video_token
    if not key or not key.strip():
        return reject(503, "仓库同步未配置。")
    length = _header(handler, "Content-Length")
    media = _header(handler, "Content-Type").partition(";")[0].strip().lower()
    if ("Transfer-Encoding" in handler.headers or "Content-Encoding" in handler.headers
            or media != "application/json" or not re.fullmatch(r"[1-9][0-9]{0,5}", length)
            or int(length) > MAX_BODY):
        return reject(400, "仅接收限定大小的仓库事件元数据。")
    timestamp = _header(handler, "X-Warehouse-Time")
    signature = _header(handler, "X-Warehouse-Signature")
    now = time.time()
    if (not re.fullmatch(r"[0-9]{10}", timestamp) or abs(int(timestamp) - now) > 180
            or not re.fullmatch(r"[0-9a-f]{64}", signature)):
        return reject(401, "同步请求无效或已过期。")
    body = handler.rfile.read(int(length))
    if len(body) != int(length) or not hmac.compare_digest(sync_signature(key, timestamp, body), signature):
        return reject(401, "同步请求无效或已过期。")
    try:
        events = parse_batch(body, now=datetime.fromtimestamp(now, LOCAL))
    except (ValueError, RecursionError, OverflowError):
        return reject(422, "事件格式、时间或证据不符合要求。")
    try:
        with app.repository.connect() as connection:
            accept_events(connection, events)
    except EventConflict:
        return reject(409, "已有事件内容冲突，请核查原始记录。")
    except Exception:
        return reject(503, "事件保存失败，请保留本地记录。")
    return app._send_json(handler, 200, {"ok": True, "data": {"accepted": len(events)}})
