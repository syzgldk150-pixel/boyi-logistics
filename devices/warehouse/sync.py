"""Opt-in, signed metadata outbox. No inbound port, redirected request, footage or saved secret."""

from __future__ import annotations

import http.client
import json
import ssl
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from shared.warehouse_contract import sync_signature

from .events import checkpoint, encode, get_checkpoint, journal, query_events, reference

ENDPOINT = "/warehouse-monitor/events/sync"


class TemporarySyncError(ValueError):
    """An idempotent batch can be resubmitted with a fresh timestamp."""


def _origin(value: str) -> tuple[str, int]:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
        or any(c.isspace() or c == "\\" for c in value)
        or parsed.port == 0
    ):
        raise ValueError("同步地址必须是无路径、无用户信息的 HTTPS 控制台源站")
    return parsed.hostname, parsed.port or 443


def _post(host: str, port: int, body: bytes, headers: dict[str, str]) -> int:
    conn = http.client.HTTPSConnection(host, port, timeout=15, context=ssl.create_default_context())
    try:
        conn.request("POST", ENDPOINT, body=body, headers=headers)
        response = conn.getresponse()
        if response.status in (408, 425, 429, 500, 502, 503, 504):
            raise TemporarySyncError("控制台暂时不可用，未推进游标")
        if response.status != 200:
            raise ValueError("控制台未确认接收，HTTP " + str(response.status))
        data = response.read(16385)
        if len(data) > 16384:
            raise ValueError("控制台响应过大")
        ack = json.loads(data)
        if not isinstance(ack, dict) or ack.get("ok") is not True or not isinstance(ack.get("data"), dict):
            raise ValueError("控制台未明确确认本批事件")
        return ack["data"].get("accepted")
    except (http.client.HTTPException, OSError) as exc:
        raise TemporarySyncError("暂时无法联络控制台，未推进游标") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("同步连接或响应异常，未推进游标") from exc
    finally:
        conn.close()


def sync_once(database: str | Path, *, origin: str, key: str, since: str | None = None) -> dict:
    """Advance the cursor only on a complete acknowledgement. Same body/IDs on a safe replay."""
    host, port = _origin(origin)
    if not key or not key.strip():
        raise ValueError("同步需要运行环境注入 WAREHOUSE_VIDEO_TOKEN")
    if not Path(database).is_file():
        raise ValueError("本地事件库不存在")
    name = reference("sync", host, port, since)
    with journal(database) as db:
        after = (get_checkpoint(db, name) or {}).get("after", 0)
        page = query_events(database, after=after, since=since)
        count = len(page["events"])
        body = encode({"schema_version": 1, "events": page["events"]}).encode("utf-8")
        if len(body) > 256 * 1024:
            raise ValueError("事件元数据超过单批大小限制")
        timestamp = str(int(time.time()))
        accepted = _post(
            host,
            port,
            body,
            {
                "Content-Type": "application/json; charset=utf-8",
                "X-Warehouse-Time": timestamp,
                "X-Warehouse-Signature": sync_signature(key, timestamp, body),
            },
        )
        if type(accepted) is not int or accepted != count:
            raise ValueError("接收数量与发送不符，未推进游标")
        if count:
            with db:
                db.execute("BEGIN IMMEDIATE")
                current = (get_checkpoint(db, name) or {}).get("after", 0)
                checkpoint(db, name, {"after": max(current, page["next_cursor"])})
    return {"accepted": count, "next_cursor": page["next_cursor"], "has_more": page["has_more"]}


def follow(
    database: str | Path,
    *,
    origin: str,
    key: str,
    since: str | None = None,
    interval: float = 8.0,
    notify: Callable[[dict], None] | None = None,
) -> None:
    """Only an explicitly started client emits heartbeats. Never block the camera writer on HTTPS."""
    if not 5 <= interval <= 60:
        raise ValueError("同步间隔需为 5 至 60 秒")
    failed = 0
    while True:
        try:
            result = sync_once(database, origin=origin, key=key, since=since)
        except TemporarySyncError:
            failed += 1
            if failed > 3:
                raise
            if notify:
                notify({"retry": failed, "state": "temporary_failure"})
            time.sleep(min(120, interval * (2**failed)))
        else:
            failed = 0
            if notify:
                notify(result)
            time.sleep(interval)
