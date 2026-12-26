"""Warehouse event wire contract for the LAN journal and Console. Standard library only."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

LOCAL = timezone(timedelta(hours=8))
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
CODE = re.compile(r"[A-Za-z0-9]{6,32}")
KINDS = frozenset({"pickup", "move", "drop", "relocate", "split", "load", "last_seen", "gap"})
LINKS = frozenset({"piece", "pallet", "candidate", "unknown"})
FIELDS = frozenset({
    "event_id", "track_id", "observed_at", "camera", "kind", "zone_candidates", "association", "code", "pallet_id",
})


def stamp(value: str | datetime) -> str:
    """Never silently assign a time zone or a historical NVR correction."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("时间必须包含时区")
    return value.astimezone(LOCAL).isoformat(timespec="milliseconds")


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def reference(prefix: str, *values: Any) -> str:
    return prefix + ":" + hashlib.sha256(encode(values).encode()).hexdigest()[:32]


def check_id(value: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value) or value in (".", ".."):
        raise ValueError("事件引用格式无效")
    return value


def validate(event: dict) -> dict:
    """The wire envelope is closed. No image, operator note, URL, path or model output can escape."""
    if not isinstance(event, dict) or not FIELDS <= event.keys() <= FIELDS | {"evidence_ref"}:
        raise ValueError("事件字段缺失或多余")
    for key in ("event_id", "track_id", "evidence_ref"):
        if key in event:
            check_id(event[key])
    if type(event["camera"]) is not int or not 1 <= event["camera"] <= 7:
        raise ValueError("机位必须为 1 至 7")
    if (not isinstance(event["kind"], str) or not isinstance(event["association"], str)
            or event["kind"] not in KINDS or event["association"] not in LINKS):
        raise ValueError("事件种类或证据类型无效")
    names = event["zone_candidates"]
    if (not isinstance(names, list) or len(names) > 8 or
            any(not isinstance(n, str) or not 1 <= len(n) <= 40 or n.strip() != n
                or not n.isprintable() or "/" in n or "\\" in n for n in names) or len(set(names)) != len(names)):
        raise ValueError("库区名称无效")
    code, pallet, association = event["code"], event["pallet_id"], event["association"]
    if pallet is not None:
        check_id(pallet)
    if association in {"piece", "pallet"}:
        if not isinstance(code, str) or not CODE.fullmatch(code):
            raise ValueError("确认关联必须绑定单一有效条码")
        if association == "pallet" and not pallet:
            raise ValueError("随托确认必须提供托盘编号")
        if event["kind"] == "gap" or "evidence_ref" not in event:
            raise ValueError("采样缺失或没有可复核证据，不能确认")
    elif code is not None:
        raise ValueError("候选或未知事件不可绑定条码")
    if event["kind"] == "gap" and (association != "unknown" or names):
        raise ValueError("缺失时段不得推断位置")
    try:
        return dict(event, observed_at=stamp(event["observed_at"]))
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("事件时间无效") from exc



def sync_signature(key: str, timestamp: str, body: bytes) -> str:
    """Sign the exact bytes in a separate domain from LAN video links."""
    message = b"warehouse-events:v1:" + timestamp.encode("ascii") + b":" + hashlib.sha256(body).hexdigest().encode("ascii")
    return hmac.digest(key.encode("utf-8"), message, "sha256").hex()
