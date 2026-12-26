"""A mock HTTPS transport is the only sink in these tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import os

import pytest

from devices.warehouse import sync
from devices.warehouse.events import append, journal

ORIGIN = "https://console.example.invalid"


@pytest.fixture
def key():
    return os.urandom(24).hex()


@pytest.fixture
def database(tmp_path, event):
    path = tmp_path / "journal.sqlite"
    with journal(path) as db, db:
        for i in range(101):
            append(db, dict(event, event_id=f"demo:{i}"), local={"memo": "cannot_leave_this_device"})
    return path


@pytest.mark.parametrize(
    "address",
    [
        "http://console.example.invalid",
        "https://user@console.example.invalid",
        "https://console.example.invalid/p",
        ORIGIN + "?session=x",
        ORIGIN + "#x",
        ORIGIN + ":0",
        "file:///demo",
        "https://no space",
    ],
)
def test_reject_invalid_https_origin(address, key, database, monkeypatch):
    monkeypatch.setattr(sync, "_post", lambda *args: pytest.fail("unexpected POST"))
    with pytest.raises(ValueError):
        sync.sync_once(database, origin=address, key=key)


def test_no_key_no_post(database, monkeypatch):
    monkeypatch.setattr(sync, "_post", lambda *args: pytest.fail("unexpected POST"))
    with pytest.raises(ValueError):
        sync.sync_once(database, origin=ORIGIN, key="")


def test_hmac_idempotence_cursor_and_empty_heartbeat(database, key, monkeypatch):
    bodies = []

    def post(host, port, body, headers):
        assert host == "console.example.invalid" and port == 443
        assert set(headers) == {"Content-Type", "X-Warehouse-Time", "X-Warehouse-Signature"}
        data = json.loads(body)
        assert len(body) <= 256 * 1024 and "cannot_leave_this_device" not in body.decode()
        assert set(data) == {"schema_version", "events"} and data["schema_version"] == 1
        msg = (
            b"warehouse-events:v1:"
            + headers["X-Warehouse-Time"].encode()
            + b":"
            + hashlib.sha256(body).hexdigest().encode()
        )
        assert hmac.new(key.encode(), msg, hashlib.sha256).hexdigest() == headers["X-Warehouse-Signature"]
        bodies.append(body)
        return 99 if len(bodies) == 1 else len(data["events"])

    monkeypatch.setattr(sync, "_post", post)
    settings = {"origin": ORIGIN, "key": key}
    with pytest.raises(ValueError):
        sync.sync_once(database, **settings)
    assert sync.sync_once(database, **settings) == {"accepted": 100, "next_cursor": 100, "has_more": True}
    assert bodies[0] == bodies[1]
    assert sync.sync_once(database, **settings) == {"accepted": 1, "next_cursor": 101, "has_more": False}
    assert sync.sync_once(database, **settings) == {"accepted": 0, "next_cursor": 101, "has_more": False}
    assert json.loads(bodies[-1]) == {"schema_version": 1, "events": []}
    assert sync.sync_once(database, **settings, since="2026-01-01T03:00:00+08:00")["accepted"] == 100


@pytest.mark.parametrize(
    ("status", "reply"),
    [
        (302, b"{}"),
        (401, b"{}"),
        (502, b"{}"),
        (200, b"not-json"),
        (200, b"[]"),
        (200, b"X" * 17000),
        (200, b'{"ok":false,"data":{"accepted":100}}'),
        (200, b'{"ok":true,"data":{"accepted":true}}'),
        (200, b'{"ok":true,"data":{"accepted":0}}'),
    ],
)
def test_bad_ack_or_redirect_cannot_advance(database, key, status, reply, monkeypatch):
    calls = []

    class MockHTTPS:
        def __init__(self, host, port, *, timeout, context):
            assert 0 < timeout <= 15 and context.check_hostname
            self.status = status

        def request(self, method, path, *, body, headers):
            calls.append((method, path))

        def getresponse(self):
            return self

        def read(self, limit):
            return reply[:limit]

        def close(self):
            pass

    monkeypatch.setattr(sync.http.client, "HTTPSConnection", MockHTTPS)
    with pytest.raises(ValueError):
        sync.sync_once(database, origin=ORIGIN, key=key)
    assert calls == [("POST", "/warehouse-monitor/events/sync")]
    monkeypatch.setattr(sync, "_post", lambda *args: 100)
    assert sync.sync_once(database, origin=ORIGIN, key=key)["next_cursor"] == 100


def test_follow_has_bounded_backoff(database, key, monkeypatch):
    pauses = []

    def offline(*args):
        raise sync.TemporarySyncError("offline")

    monkeypatch.setattr(sync, "_post", offline)
    monkeypatch.setattr(sync.time, "sleep", pauses.append)
    with pytest.raises(sync.TemporarySyncError):
        sync.follow(database, origin=ORIGIN, key=key)
    assert pauses == [16, 32, 64]
