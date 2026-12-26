"""Exercise the real Console receiver using a memory-only HTTP exchange and fake repository."""

from __future__ import annotations

import io
import json
import os
from contextlib import nullcontext
from datetime import datetime
from email.message import Message
from types import SimpleNamespace

from console.services import warehouse_ingest
from devices.warehouse import sync
from devices.warehouse.events import LOCAL, append, journal, stamp


def test_device_signature_ingest_and_heartbeat_without_network(tmp_path, event, monkeypatch):
    received = []
    key = os.urandom(24).hex()
    repo = SimpleNamespace(connect=lambda: nullcontext(None))
    app = SimpleNamespace(settings=SimpleNamespace(warehouse_video_token=key), repository=repo)

    def response(handler, status, data):
        handler.status = status
        handler.reply = io.BytesIO(json.dumps(data).encode())

    app._send_json = response
    monkeypatch.setattr(warehouse_ingest, "accept_events", lambda conn, rows: received.append(rows))

    class MemoryExchange:
        def __init__(self, *args, **kwargs):
            self.headers = Message()

        def request(self, method, endpoint, body, headers):
            assert method == "POST" and endpoint == "/warehouse-monitor/events/sync"
            for name, value in headers.items():
                self.headers[name] = value
            self.headers["Content-Length"] = str(len(body))
            self.rfile = io.BytesIO(body)

        def getresponse(self):
            warehouse_ingest.sync_events(app, self)
            return self

        def read(self, amount):
            return self.reply.read(amount)

        def close(self):
            pass

    monkeypatch.setattr(sync.http.client, "HTTPSConnection", MemoryExchange)
    database = tmp_path / "events.sqlite"
    observation = dict(event, observed_at=stamp(datetime.now(LOCAL)))
    with journal(database) as db, db:
        append(db, observation, local={"private": "not transmitted"})
    for expected in (1, 0):
        assert sync.sync_once(database, origin="https://example.invalid", key=key)["accepted"] == expected
    assert received == [[observation], []]
