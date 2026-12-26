"""The existing service authenticates first. No real ASGI application is started in these tests."""

from __future__ import annotations

import asyncio
import sys
from types import ModuleType

import pytest

from devices.warehouse.playback import PlaybackChannel, create_app


def run(
    query=b"channel=2",
    *,
    status=303,
    target=b"/play?date=2026-01-01&time=10%3A01",
    method="GET",
    path="/open",
    duplicate=False,
    transport="http",
):
    scope = {"type": transport, "method": method, "path": path, "query_string": query}
    sent, seen = [], []
    headers = [
        (b"content-length", b"0"),
        (b"Location", target),
        (b"set-cookie", b"demo-sealed-session"),
        (b"cache-control", b"no-store"),
    ]
    if duplicate:
        headers.append((b"location", b"/play?date=2026-01-01"))
    original = {"type": "http.response.start", "status": status, "headers": headers}
    body = {"type": "http.response.body", "body": b"unchanged"}

    async def send(message):
        sent.append(message)

    async def downstream(received, receive, forward):
        seen.append(received)
        await forward(original)
        await forward(body)

    asyncio.run(PlaybackChannel(downstream)(scope, None, send))
    assert seen == [scope] and seen[0] is scope
    assert len(sent) == 2 and sent[1] is body
    assert original["headers"][1][1] == target
    assert sent[0]["headers"][:1] == headers[:1] and sent[0]["headers"][2:] == headers[2:]
    assert sent[0]["status"] == status
    return sent[0], original


@pytest.mark.parametrize("channel", range(1, 8))
@pytest.mark.parametrize(
    "target",
    [
        b"/play?date=2026-01-01",
        b"/play?date=2026-01-01&time=10%3A01",
        b"/play?code=DEMO001&scan=2026-01-01+10%3A01",
    ],
)
def test_preserves_original_successful_redirect_and_session(channel, target):
    query = b"exp=1&channel=" + str(channel).encode()
    sent, original = run(query, target=target)
    assert sent is not original
    assert sent["headers"][1] == (b"Location", target + b"&channel=" + str(channel).encode())


@pytest.mark.parametrize(
    "query",
    [
        b"",
        b"other=3",
        b"channel=0",
        b"channel=8",
        b"channel=01",
        b"channel=3&channel=4",
        b"channel=2&channel=",
        b"channel=2&ch%61nnel=2",
        b"channel=2%26channel=1",
        b"channel=+2",
        b"channel=%FF",
        b"channel=1%00",
        b"channel=1&" + b"x=2&" * 40,
    ],
)
def test_invalid_or_duplicate_camera_values_are_ignored(query):
    sent, original = run(query)
    assert sent is original


@pytest.mark.parametrize(
    "options",
    [
        {"status": 200},
        {"status": 302},
        {"status": 401},
        {"status": 403},
        {"status": 422},
        {"status": 500},
        {"method": "POST"},
        {"path": "/play"},
        {"path": "/other/open"},
        {"transport": "websocket"},
        {"target": b"https://host.example.invalid/play?date=2026-01-01"},
        {"target": b"//example.invalid/play?date=2026-01-01"},
        {"target": b"/play?date=x&channel=3"},
        {"target": b"/play?code=DEMO001"},
        {"target": b"/play?date=demo#alias"},
        {"target": b"/play?date=demo\r\n"},
        {"duplicate": True},
    ],
)
def test_no_new_entrypoint_no_bypass_no_nonlocal_rewrites(options):
    sent, original = run(**options)
    assert sent is original


def test_factory_imports_only_on_explicit_request_and_rejects_unknown_mapping(monkeypatch):
    fake = ModuleType("warehouse_vision.video_service")
    fake.CHANNEL_IDS = {3, 5, 7, 2, 4, 1, 6}
    fake.app = object()
    monkeypatch.setitem(sys.modules, "warehouse_vision.video_service", fake)
    assert create_app().service is fake.app
    fake.CHANNEL_IDS = {1, 2, 3, 9}
    with pytest.raises(RuntimeError):
        create_app()
