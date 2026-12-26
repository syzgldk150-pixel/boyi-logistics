"""No production data, camera or credentials. Exercise raw signed metadata boundaries."""
from __future__ import annotations

from datetime import datetime, timedelta
from email.message import Message
import io
import time
from types import SimpleNamespace

import pytest

from console.services.page_tools import Post
from shared.warehouse_contract import LOCAL, encode, stamp, sync_signature
from shared.warehouse_store import parse_batch


def observation(serial=1, **values):
    return {
        "event_id": f"event:{serial}", "track_id": "track:one",
        "observed_at": stamp(datetime.now(LOCAL) - timedelta(minutes=2)),
        "kind": "drop", "camera": 2, "zone_candidates": ["武冈"],
        "association": "piece", "code": "DEMO0001", "pallet_id": "pallet:a", "evidence_ref": f"ref:{serial}",
        **values,
    }


def send(events, repository, *, expired=False, tampered=False, duplicate=False, raw=None, key="x" * 37):
    body = raw if raw is not None else encode({"schema_version": 1, "events": events}).encode()
    ts = str(int(time.time()) - (999 if expired else 0))
    headers = Message()
    headers["Content-Type"] = "application/json; charset=utf-8"
    headers["Content-Length"] = str(len(body))
    headers["X-Warehouse-Time"] = ts
    headers["X-Warehouse-Signature"] = sync_signature(key, ts, body if not tampered else b"")
    if duplicate:
        headers["Content-Length"] = str(len(body))
    handler = SimpleNamespace(headers=headers, rfile=io.BytesIO(body))
    app = SimpleNamespace(settings=SimpleNamespace(warehouse_video_token=key), repository=repository,
                          _send_json=lambda _h, status, data: (status, data))
    return Post.sync_events(app, handler)


def test_signature_and_payload_fail_closed_without_touching_the_database():
    assert send([], None, key="")[0] == 503
    assert send([], None, expired=True)[0] == 401
    assert send([], None, tampered=True)[0] == 401
    assert send([], None, duplicate=True)[0] == 400
    assert send([], None, raw=b"x" * 262145)[0] == 400
    assert send([], None, raw=b'{"schema_version":1,"events":[],"events":[]}')[0] == 422
    assert send([observation()], None)[0] == 503


@pytest.mark.parametrize("changes", [
    {"camera": True}, {"camera": 8}, {"kind": "final"}, {"association": []},
    {"kind": "gap"}, {"zone_candidates": ["武冈", "武冈"]}, {"pallet_id": "../file"},
    {"code": None}, {"association": "candidate"}, {"evidence_ref": "https://invalid.example"},
    {"observed_at": "2026-12-25 10:02:00"}, {"image": "should-never-be-accepted"},
])
def test_invalid_event_blocks_the_batch(changes):
    assert send([observation(), observation(2, **changes)], None)[0] == 422


@pytest.mark.parametrize("offset", [timedelta(hours=1), -timedelta(days=65)])
def test_out_of_window_observation_blocks_the_batch(offset):
    # Test collection and execution can be over an hour apart in the full suite.
    when = stamp(datetime.now(LOCAL) + offset)
    assert send([observation(), observation(2, observed_at=when)], None)[0] == 422


def test_empty_heartbeat_and_duplicate_ids():
    now = datetime.now(LOCAL)
    assert parse_batch(b'{"schema_version":1,"events":[]}', now=now) == []
    assert send([observation(), observation()], None)[0] == 422
    assert send([observation(i) for i in range(101)], None)[0] == 422
