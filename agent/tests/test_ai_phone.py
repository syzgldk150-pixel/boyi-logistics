"""Offline protocol and opt-in, isolated MySQL integration checks. No real phone traffic."""

import asyncio
import base64
from datetime import timedelta
from pathlib import Path
import os
import secrets
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from agent.ai_service.api import action, router
from agent.ai_service.dialogue import Dialog, public_route
from agent.ai_service.media import Vault, Tape
from agent.ai_service.policy import Settings, Knowledge, candidates, today, utc
from agent.ai_service.store import Store, uid
from agent.ai_service.service import Service


SITE = "测试网点甲"
CODES = ["R00000000001", "R00000000002"]
PHONE = "1" + "3" + "0" * 9


def pickup():
    rows = [dict(billNumberMain=c, isSigns="0", pcs=2, dispatchMode="自提") for c in CODES]
    stats = {
        "arrival_source_proof": {"complete": True},
        "source_account": "example",
        "arrivals": {
            c: [
                dict(business_date=today() - timedelta(days=1), arrived_quantity=1),
                dict(business_date=today(), arrived_quantity=2, expected_quantity=2, destination_station=SITE),
            ]
            for c in CODES
        },
    }
    details = {c: [dict(recipient_name="虚构客户甲", recipient_phone=PHONE, destination_station=SITE)] for c in CODES}
    return rows, stats, details


def test_preview_fail_closed_and_merge():
    rows, stats, details = pickup()
    assert candidates(rows, stats, details, {}, set())[0]["bills"] == CODES
    for change in ("phone", "site", "sign", "unknown", "partial", "previous", "blocked", "ambiguous"):
        rows, stats, details = pickup()
        d = details[CODES[0]][0]
        if change == "phone":
            d["recipient_phone"] = "***"
        if change == "site":
            d["destination_station"] = "其他站"
        if change == "sign":
            rows[0]["isSigns"] = "1"
        if change == "unknown":
            stats["arrivals"][CODES[0]][1]["arrived_quantity"] = None
        if change == "partial":
            stats["arrivals"][CODES[0]][1]["arrived_quantity"] = 1
        if change == "ambiguous":
            details[CODES[0]].append(dict(d))
        result = candidates(
            rows,
            stats,
            details,
            {CODES[0]: "已联系"} if change == "previous" else {},
            {PHONE} if change == "blocked" else set(),
        )
        assert result[0]["reason"]
    stats["arrival_source_proof"]["complete"] = False
    with pytest.raises(ValueError):
        candidates(rows, stats, details, {}, set())


def test_defaults_and_contact_policy():
    cfg = Settings()
    assert not (cfg.outbound or cfg.sms or cfg.incoming)
    assert cfg.wait_seconds == 15 and cfg.retain_days == 90
    with pytest.raises(ValueError):
        Settings(windows=["01:00-02:00"])
    with pytest.raises(ValueError):
        Knowledge().message()
    with pytest.raises(ValueError):
        Knowledge(template="bad")
    with pytest.raises(ValueError):
        Knowledge(template="【博益物流】{提货地址.__class__} {营业时间} {网点电话}")


def test_dialogue_repeats_number_before_lookup_and_handoff():
    async def scenario():
        called = []

        async def track(provider, number):
            called.append((provider, number))
            return {
                "tracking_number": number,
                "route_rows": [
                    {"scan_time": "2026-12-13 10:20:00", "description": "已签收 " + PHONE, "contact": PHONE}
                ],
            }

        d = Dialog(Knowledge(), None, track, "test")
        assert "对吗" in (await d.answer("查单" + CODES[0])).text
        assert not called
        result = await d.answer("对")
        assert result.code == CODES[0] and PHONE not in result.text and "签收" in result.text
        assert (await d.answer("运费怎么算")).action == "handoff"
        assert (await d.answer("请不要录音")).action == "privacy"
        assert (await d.answer("打错了")).action == "refused"
        assert (await d.answer("")).action == "answer"
        assert (await d.answer("")).action == "handoff"
        with pytest.raises(ValueError):
            public_route({"tracking_number": "other"}, CODES[0])

    asyncio.run(scenario())


def test_account_scope_and_station_follow_business_data():
    rows, stats, details = pickup()
    first = candidates(rows, stats, details, {}, set())[0]
    stats["source_account"] = "another"
    assert candidates(rows, stats, details, {}, set())[0]["recipient_hash"] != first["recipient_hash"]
    for code in CODES:
        details[code][0]["destination_station"] = "测试网点乙"
        stats["arrivals"][code][-1]["destination_station"] = "测试网点乙"
    assert candidates(rows, stats, details, {}, set())[0]["bills"] == CODES
    assert not candidates(rows, stats, details, {}, set())[0]["reason"]


def test_station_and_latest_source_conflicts():
    rows, stats, details = pickup()
    details[CODES[1]][0]["recipient_name"] = "另一位收件人"
    assert all(i["reason"] for i in candidates(rows, stats, details, {}, set()))
    rows, stats, details = pickup()
    stats["signs"] = {CODES[0]: {"scan_type": "签收"}}
    stats["arrivals"][CODES[1]][1]["destination_station"] = "其它站点"
    assert all(i["reason"] for i in candidates(rows, stats, details, {}, set()))


def test_viewer_cannot_bypass_operation_permissions():
    app = FastAPI()
    app.include_router(
        router(
            lambda request: SimpleNamespace(actor_id="viewer"),
            lambda principal, permission: permission == "ai_service:view",
        )
    )
    with TestClient(app) as c:
        for op in (
            "play",
            "upload",
            "publish",
            "callback",
            "check",
            "settings",
            "confirm",
            "sms",
            "redial",
            "pair",
            "devices",
            "revoke",
        ):
            assert c.post("/internal/v1/admin/ai-service/" + op, json={}).status_code == 403


def test_unauthorized_device():
    app = FastAPI()
    app.state.voice = SimpleNamespace(connect=None)
    service = Service(
        None,
        gateway=None,
        source=None,
        accounts=lambda: [],
        track=None,
        vault=None,
        speech=None,
        device_key=secrets.token_hex(),
        notify=None,
        console_url="",
        authorize=None,
        hold=None,
    )
    app.state.voice = service
    app.include_router(router(None, None))
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("wss://testserver/voice/v1/device"):
                pass


class FakeNLS:
    ready = True

    async def authorize(self):
        return None

    async def transcribe(self, rate, frames, on_event):
        await asyncio.Event().wait()

    async def synthesize(self, text, rate):
        yield bytes(160)


class Device:
    def __init__(self):
        self.events = []

    async def send_text(self, text):
        self.events.append(text)

    async def close(self):
        pass


@pytest.fixture
def store():
    socket = os.getenv("BOYI_VOICE_TEST_SOCKET")
    if not socket:
        pytest.skip("requires private throwaway MySQL socket")
    import pymysql

    db = "test_voice_" + uid()

    def connect(name):
        return pymysql.connect(unix_socket=socket, user="root", database=name, charset="utf8mb4")

    with connect(None) as c:
        with c.cursor() as q:
            q.execute("SELECT @@skip_networking")
            assert q.fetchone()[0] == 1
            q.execute(f"CREATE DATABASE {db} CHARACTER SET utf8mb4")
            q.execute(f"USE {db}")
            sql = (Path(__file__).parents[1] / "migrations" / "123_ai_service.sql").read_text()
            sql += (Path(__file__).parents[1] / "migrations" / "124_voice_workstation.sql").read_text()
            for stmt in sql.split(";"):
                if stmt.strip():
                    q.execute(stmt)
            q.execute(
                "CREATE TABLE waybill_data(tracking_number VARCHAR(64), recipient_name VARCHAR(80),recipient_phone VARCHAR(20), destination_station VARCHAR(50))"
            )
            for code in CODES:
                q.execute("INSERT INTO waybill_data VALUES (%s,'虚构收件人',%s,%s)", (code, PHONE, SITE))
        c.commit()
    yield Store(lambda: connect(db))


@pytest.mark.parametrize(
    "end",
    [
        "notice",
        "missed",
        "human",
        "unknown",
        "privacy",
        "changed",
        "timeout",
        "refused",
        "interrupted",
        "inbound",
        "handoff_race",
        "pending_restart",
        "paused",
        "account_change",
    ],
)
def test_local_mysql_line(store, tmp_path, monkeypatch, end):
    monkeypatch.setattr(Settings, "allowed", lambda self: True)

    async def scenario():
        rows, stats, _ = pickup()

        async def source(account):
            return rows, stats

        dev = Device()
        vault = Vault(tmp_path, base64.b64encode(secrets.token_bytes(32)))
        s = Service(
            store,
            gateway=None,
            source=source,
            accounts=lambda: [{"id": "example", "name": "测试业务账号"}],
            track=None,
            vault=vault,
            speech=FakeNLS(),
            device_key=secrets.token_hex(),
            notify=lambda *_: True,
            console_url="https://example.invalid",
            authorize=lambda _: True,
            hold=lambda: False,
        )
        s.socket = dev

        async def invoke(op, **kwargs):
            return await action(s, "9", op, kwargs)

        await s.event("STATE 1 0 0 1")
        book = Knowledge(address="示例地址", hours="上午", phone="00000000")
        draft = await invoke("draft", knowledge=book.model_dump())
        await invoke("publish", id=draft["id"], revision=0)
        cfg = Settings(account="example", notify_id="ou_example", incoming=True, outbound=True, sms=True)
        if end == "inbound":
            # Disabled lines still log unanswered rings, without sending an answer.
            await s.event("RING")
            await s.event("NUMBER " + PHONE)
            await s.event("MISSED")
            assert not dev.events and store.status()["counts"]["missed"] == 1
        await invoke("settings", config=cfg.model_dump(), revision=1)
        if end == "inbound":
            await s.event("RING")
            assert dev.events == ["ANSWER"]
            await s.event("NUMBER +86" + PHONE)
            await s.event("RATE 16000")
            await s.event("ACTIVE")
            await asyncio.sleep(0.04)
            await s.event("PCM " + base64.b64encode(bytes(640)).decode())
            await s.call.heard("SentenceBegin", "")
            assert dev.events[-1] == "STOP"
            await s.call.heard("SentenceEnd", "请转人工")
            await asyncio.sleep(0.06)
            assert s.device()["waiting"]
            await s.event("TAKEN")
            await s.event("END")
            row = store.status()["calls"][0]
            assert row["media_state"] == "PARTIAL" and not row["links"] and PHONE != row["phone"]
            await invoke("link", id=row["id"], bill=CODES[0])
            assert store.status(CODES[0])["calls"][0]["media"] == row["media"]
            assert store.status()["counts"]["incoming"] == 1
            assert not any(x.startswith("SMS ") or x == "HANG" for x in dev.events)
            await s.shutdown()
            return
        batch = (await invoke("preview"))["id"]
        item = store.status()["batches"][0]["items"][0]
        assert item["bills"] == CODES and not dev.events
        if end == "changed":
            rows[0]["isSigns"] = "1"
        if end == "account_change":
            cfg.account = "other"
            with pytest.raises(ValueError):
                await invoke("settings", config=cfg.model_dump(), revision=2)
            s.accounts = lambda: [{"id": "other", "name": "测试账号乙"}]
            await invoke("settings", config=cfg.model_dump(), revision=2)
            with pytest.raises(ValueError):
                await invoke("confirm", id=batch, ids=[item["id"]], request_id=uid())
            assert not dev.events
            await s.shutdown()
            return
        if end == "paused":
            await s.event("STATE 1 1 0 1")
            await invoke("confirm", id=batch, ids=[item["id"]], request_id=uid())
            await invoke("pause", id=batch, request_id=uid())
            assert store.status()["batches"][0]["state"] == "PAUSED"
            await invoke("stop", id=batch, request_id=uid())
            await s.event("STATE 1 0 0 1")
            assert not dev.events and not store.status()["batches"]
            await s.shutdown()
            return
        await invoke("confirm", id=batch, ids=[item["id"]], request_id=uid())
        for _ in range(120):
            if dev.events or s.worker.done():
                break
            await asyncio.sleep(0.01)
        if end == "changed":
            assert not dev.events and not s.last_error
            await s.shutdown()
            return
        assert len(dev.events) == 1 and dev.events[0].startswith("DIAL "), s.last_error
        cid = s.call.id
        if end == "unknown":
            store.recover()
            assert store.status()["calls"][0]["state"] == "UNKNOWN"
            assert store.status()["batches"][0]["state"] == "PAUSED"
            assert len(dev.events) == 1
            await s.shutdown()
            return
        if end == "pending_restart":
            await s.event("MISSED")
            await invoke("sms", id=cid, request_id=uid())
            store.recover()
            row = store.status()["calls"][0]
            assert row["sms_state"] == "UNKNOWN" and row["todo"] == "TODO"
            with pytest.raises(ValueError):
                await invoke("sms", id=cid, request_id=uid())
            assert sum(x.startswith("SMS ") for x in dev.events) == 1
            await s.shutdown()
            return
        if end == "missed":
            await s.event("MISSED")
            assert len(dev.events) == 1 and store.status()["counts"]["todo"] == 1
            with pytest.raises(ValueError):
                await invoke("callback", id=cid)
            await invoke("claim", id=cid)
            assert (await invoke("callback", id=cid))["phone"] == PHONE
            await invoke("sms", id=cid, request_id=uid())
            await invoke("redial", id=cid, request_id=uid())
            await s.event("MISSED")
            with pytest.raises(ValueError):
                await invoke("redial", id=cid, request_id=uid())
        else:
            await s.event("ACTIVE")
            await s.event("RATE 8000")
            await s.event("PCM " + base64.b64encode(bytes(160)).decode())
            await asyncio.sleep(0.04)
            assert dev.events[-1].startswith("DRAIN ")
            if end == "notice":
                unrelated = "R00000000003"
                await invoke("link", id=cid, bill=unrelated)
                assert unrelated not in store.exclusions()[0] and set(store.exclusions()[0]) == set(CODES)
                await s.event("DONE " + dev.events[-1].split()[1])
                await asyncio.sleep(0.02)
            elif end == "human":
                await s.call.handoff("投诉")
                await s.event("TAKEN")
                assert not any(e == "HANG" for e in dev.events)
            elif end == "privacy":
                await s.call.answer("不同意录音")
            elif end == "refused":
                await s.call.heard("SentenceEnd", "打错了")
                await asyncio.sleep(0.06)
            elif end == "handoff_race":
                s.call.cfg.wait_seconds = 0.01
                await s.call.handoff("费用咨询")
                await asyncio.sleep(0.06)
                previous = dev.events[-1]
                assert previous.startswith("DRAIN ")
                await s.event("TAKEN")
                await s.event("DONE " + previous.split()[1])
                await asyncio.sleep(0.03)
                assert "HANG" not in dev.events
            elif end == "timeout":
                s.call.cfg.wait_seconds = 0.01
                await s.call.handoff("投诉")
                await asyncio.sleep(0.09)
                await s.event("DONE " + dev.events[-1].split()[1])
                await asyncio.sleep(0.03)
                assert "HANG" in dev.events
            await s.event("END")
            first = store.status(CODES[0])["calls"][0]
            second = store.status(CODES[1])["calls"][0]
            if end == "interrupted":
                assert first["state"] == "CALLBACK" and first["todo"] == "TODO" and not first["sms_state"]
            if end == "privacy":
                assert first["media_state"] == "REFUSED" and not first["media"]
            else:
                assert first["media"] == second["media"] and len(first["media"]) == 1
                rid = first["media"][0]["id"]
                assert base64.b64decode((await invoke("play", id=rid))["audio"]).startswith(b"RIFF")
                assert not vault.path(rid).read_bytes().startswith(b"RIFF")
                if end == "human":
                    assert first["media_state"] == "PARTIAL"
                    await invoke("upload", id=cid, audio=base64.b64encode(Tape(8000).wav()).decode())
                await invoke("hold", id=rid, hold=True)
                store.run("UPDATE voice_recordings SET expires=%s WHERE id=%s", utc(), rid)
                vault.expire(store)
                assert vault.path(rid).exists()
                await invoke("hold", id=rid, hold=False)
                vault.expire(store)
                assert not vault.path(rid).exists()
        sent = [e for e in dev.events if e.startswith("SMS ")]
        assert len(sent) == int(end in ("notice", "missed"))
        if sent:
            rid = sent[0].split()[1]
            await s.event("SMS " + rid + " SENT")
            await s.event("SMS " + rid + " DELIVERED")
            assert any(c["sms_state"] == "DELIVERED" for c in store.status()["calls"])
            with pytest.raises(ValueError):
                await invoke("sms", id=cid, request_id=uid())
        await s.shutdown()

    asyncio.run(scenario())


def test_nls_refresh_and_stream_contracts(monkeypatch):
    import json
    import time
    import httpx
    from agent.ai_service import speech

    async def scenario():
        issued = []
        streams = []

        async def post(self, url, *, data):
            assert url == speech.META and data["Action"] == "CreateToken"
            assert data["Signature"] and data["SignatureNonce"]
            issued.append(1)
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"Token": {"Id": uid(), "ExpireTime": int(time.time()) + 3600}},
            )

        monkeypatch.setattr(httpx.AsyncClient, "post", post)
        nls = speech.Speech("", uid(), uid(), access_id=uid(), access_secret=uid())
        await asyncio.gather(nls.authorize(), nls.authorize())
        assert len(issued) == 1
        nls.expiry = 0
        await nls.authorize()
        assert len(issued) == 2
        events = []

        def event(name, payload=None):
            return json.dumps({"header": {"status": 20000000, "name": name}, "payload": payload or {}})

        class Socket:
            def __init__(self, url, **kwargs):
                self.tts = url == speech.TTS
                if self.tts:
                    assert "X-NLS-Token" in kwargs["additional_headers"]
                    self.results = [event("SynthesisStarted"), bytes(240), event("SynthesisCompleted")]
                else:
                    assert url.startswith(speech.ASR + "?token=")
                    self.results = [
                        event("TranscriptionStarted"),
                        event("SentenceBegin"),
                        event("SentenceEnd", {"result": "测试"}),
                    ]
                self.commands = []
                streams.append(self.commands)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            async def send(self, data):
                if isinstance(data, str):
                    self.commands.append(json.loads(data))

            async def recv(self):
                if self.results:
                    return self.results.pop(0)
                await asyncio.Event().wait()

        monkeypatch.setattr(speech, "connect", Socket)
        assert [x async for x in nls.synthesize("测试", 8000)] == [bytes(240)]
        assert [msg["header"]["name"] for msg in streams[0]] == ["StartSynthesis", "RunSynthesis", "StopSynthesis"]
        assert streams[0][0]["header"]["namespace"] == "FlowingSpeechSynthesizer"
        assert streams[0][0]["payload"]["sample_rate"] == 8000
        done = asyncio.Event()

        async def on_event(kind, text):
            events.append((kind, text))
            if kind == "SentenceEnd":
                done.set()

        task = asyncio.create_task(nls.transcribe(16000, asyncio.Queue(), on_event))
        await asyncio.wait_for(done.wait(), 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert events == [("SentenceBegin", ""), ("SentenceEnd", "测试")]
        assert streams[1][0]["header"]["namespace"] == "SpeechTranscriber"
        assert streams[1][0]["payload"]["sample_rate"] == 16000
        assert len(issued) == 2

    asyncio.run(scenario())


def test_knowledge_gateway_can_select_but_never_speak_generated_content():
    from agent.ai_tasks.gateway import AITaskGateway
    from agent.ai_service.dialogue import organize

    class Model:
        def public_status(self):
            return {"configured": True, "provider": "test", "model": "offline"}

        async def chat(self, messages, **kwargs):
            if "整理成单条" in messages[0]["content"]:
                return {"content": '{"kind":"规则","question":"咨询费用","answer":"转人工"}'}
            if "门店地址" in messages[1]["content"]:
                return {"content": '{"index":0,"answer":"模型额外内容不得播报"}'}
            return {"content": '{"index":999,"answer":"模型错误"}'}

    async def scenario():
        gateway = AITaskGateway(Model())
        assert (await organize(gateway, "费用转人工", "9"))["kind"] == "规则"
        d = Dialog(Knowledge(address="仅测试提货点"), gateway, None, "offline")
        assert (await d.answer("门店地址")).text == "仅测试提货点"
        d.context.clear()
        assert (await d.answer("没有依据的咨询")).action == "handoff"

    asyncio.run(scenario())


def test_conflicting_or_uncertain_tracking_times_are_not_disclosed():
    stamp = "2026-12-13 01:10:00"
    payload = {
        "tracking_number": CODES[0],
        "route_rows": [{"time": stamp, "status": "已签收"}, {"time": stamp, "status": "到件"}],
    }
    with pytest.raises(ValueError):
        public_route(payload, CODES[0])
    payload["route_rows"][0]["time"] = "未知"
    with pytest.raises(ValueError):
        public_route(payload, CODES[0])


def test_workstation_private_ws_and_matching_credentials(store, tmp_path):
    from agent.ai_service.workstation import private_peer

    def peer(host, scheme):
        return SimpleNamespace(client=SimpleNamespace(host=host), url=SimpleNamespace(scheme=scheme))

    assert not private_peer(peer("203.0.113.1", "wss"))
    assert not private_peer(peer("100.90.10.1", "ws"))
    assert private_peer(peer("100.90.10.1", "wss"))

    async def scenario():
        async def lookup(provider, code):
            assert code == CODES[0]
            return {"tracking_number": code, "route_rows": [{"status": "已签收", "time": "2026-12-14 16:40"}]}

        s = Service(
            store,
            gateway=None,
            source=None,
            accounts=lambda: [],
            track=lookup,
            vault=Vault(tmp_path, base64.b64encode(secrets.token_bytes(32))),
            speech=None,
            device_key="",
            notify=lambda *_: True,
            console_url="https://example.invalid",
            authorize=lambda _: False,
            workstation_access=lambda actor: actor == "9",
            hold=lambda: False,
        )
        w = s.trial
        draft = await action(
            s, "9", "draft", {"knowledge": Knowledge(address=SITE, hours="上午", phone="00000000").model_dump()}
        )
        await action(s, "9", "publish", {"id": draft["id"], "revision": 0})
        await action(s, "9", "settings", {"config": Settings(notify_id="ou_example").model_dump(), "revision": 1})
        code = (await action(s, "9", "pair", {}))["code"]
        store.run("UPDATE voice_workstation SET expires=%s", utc() - timedelta(seconds=1))
        with pytest.raises(ValueError):
            w.authenticate("PAIR", code)
        code = (await action(s, "9", "pair", {}))["code"]
        key = w.authenticate("PAIR", code)
        with pytest.raises(ValueError):
            w.authenticate("PAIR", code)
        assert w.authenticate("JOIN", key) == "9"
        with pytest.raises(ValueError):
            await action(s, "9", "pair", {})
        assert (await action(s, "9", "devices", {}))["paired"]
        device = w.ws = Device()
        await w.event("PING")
        tag = uid()[:16] + " "

        async def send(msg):
            await w.event(tag + msg)

        await send("RING " + PHONE)
        assert device.events[-1] == tag + "ANSWER"
        await send("ACTIVE")
        await send("RATE 16000")
        await asyncio.sleep(0.04)
        assert device.events[-1].startswith(tag + "SAY 1 您好")
        await send("PCM " + base64.b64encode(bytes(640)).decode())
        assert w.call.frames.empty()
        await send("DONE 1")
        await asyncio.sleep(0.04)
        await send("BEGIN")
        await send("FINAL " + CODES[0])
        await asyncio.sleep(0.05)
        assert "我听到的单号" in device.events[-1]
        await send("FINAL 确认")
        await asyncio.sleep(0.07)
        assert "已签收" in device.events[-1]
        await send("MANUAL")
        await send("END")
        row = store.status(CODES[0])["calls"][0]
        assert row["direction"] == "TRIAL" and row["media_state"] == "PARTIAL"
        assert row["media"] and not s.socket and not s.call
        await action(s, "9", "link", {"id": row["id"], "bill": CODES[1]})
        assert store.status(CODES[1])["calls"][0]["media"] == row["media"]
        with pytest.raises(ValueError):
            await action(s, "9", "block", {"id": row["id"]})
        await send("RING " + PHONE)
        await send("MISSED")
        assert not any(store.status()["counts"].values())
        await action(s, "9", "revoke", {})
        with pytest.raises(ValueError):
            w.authenticate("JOIN", key)
        assert not w.online
        await s.shutdown()

    asyncio.run(scenario())


def test_workstation_ws_enrollment_and_revocation(store, tmp_path):
    access = {"9"}
    app = FastAPI()
    service = Service(
        store,
        gateway=None,
        source=None,
        accounts=lambda: [],
        track=None,
        vault=Vault(tmp_path, base64.b64encode(secrets.token_bytes(32))),
        speech=FakeNLS(),
        device_key="",
        notify=lambda *_: False,
        console_url="https://example.invalid",
        authorize=lambda _: False,
        workstation_access=access.__contains__,
        hold=lambda: False,
    )
    app.state.voice = service
    app.include_router(router(lambda _: SimpleNamespace(actor_id="9"), lambda *_: True))
    endpoint = "wss://testserver/voice/v1/local"
    path = "/internal/v1/admin/ai-service/"
    with TestClient(app, client=("100.90.20.1", 51388)) as client:

        def invoke(op, **payload):
            reply = client.post(path + op, json=payload)
            assert reply.status_code == 200
            return reply.json()["data"]

        code = invoke("pair")["code"]
        with client.websocket_connect(endpoint) as ws:
            ws.send_text("PAIR " + code)
            action_name, key = ws.receive_text().split()
            assert action_name == "BOUND" and len(key) == 64
        with client.websocket_connect(endpoint) as ws:
            ws.send_text("PAIR " + code)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        with client.websocket_connect(endpoint) as ws:
            ws.send_text("JOIN " + key)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        draft = invoke("draft", knowledge=Knowledge(address=SITE, hours="上午", phone="00000000").model_dump())
        invoke("publish", id=draft["id"], revision=0)
        invoke("settings", config=Settings(notify_id="ou_example").model_dump(), revision=1)
        with client.websocket_connect(endpoint) as ws:
            ws.send_text("JOIN " + key)
            assert ws.receive_text() == "READY"
            ws.send_text("PING")
            assert ws.receive_text() == "PONG"
            assert invoke("devices")["online"]
            with client.websocket_connect(endpoint) as duplicate:
                duplicate.send_text("JOIN " + key)
                with pytest.raises(WebSocketDisconnect):
                    duplicate.receive_text()
            tag = uid()[:16] + " "
            ws.send_text(tag + "RING " + PHONE)
            assert ws.receive_text() == tag + "ANSWER"
            ws.send_text(tag + "RATE 8000")
            ws.send_text(tag + "ACTIVE")
            assert ws.receive_text().startswith(tag + "SAY 1 ")
            ws.send_text(tag + "PCM " + base64.b64encode(bytes(320)).decode())
            ws.send_text(tag + "END")
            ws.send_text("PING")
            assert ws.receive_text() == "PONG"
            assert store.status()["calls"][0]["media_state"] == "SAVED"
            assert invoke("revoke")["revoked"]
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        assert not invoke("devices")["online"]
        with client.websocket_connect(endpoint) as ws:
            ws.send_text("JOIN " + key)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()


def test_manual_recheck_skips_history_and_always_reads_current_blocklist(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    queries = []
    blocked = []

    def read(sql):
        if "voice_blocklist" in sql:
            queries.append("blocked")
            return blocked
        assert "voice_calls" in sql and "direction='OUT'" in sql
        queries.append("history")
        return [{"bills": CODES, "notified": 1}]

    rows, stats, details = pickup()
    store = Store(None)
    monkeypatch.setattr(store, "tx", lambda: nullcontext(SimpleNamespace(all=read)))
    monkeypatch.setattr(store, "details", lambda codes: details)
    service = SimpleNamespace(source=AsyncMock(return_value=(rows, stats)), store=store)
    cfg = SimpleNamespace(account="example")
    assert all(item["reason"] == "已通知" for item in asyncio.run(Service.fetch(service, cfg)))
    assert queries == ["history", "blocked"]
    queries.clear()
    assert not asyncio.run(Service.fetch(service, cfg, manual=True))[0]["reason"]
    blocked.append({"phone": PHONE})
    assert all(item["reason"] == "已停止联系" for item in asyncio.run(Service.fetch(service, cfg, manual=True)))
    assert queries == ["blocked", "blocked"]
    stats["source_account"] = "different"
    with pytest.raises(ValueError, match="账号不符"):
        asyncio.run(Service.fetch(service, cfg, manual=True))
    assert queries == ["blocked", "blocked"]


def test_lab_preview_and_trial_are_isolated_on_private_socket(store, tmp_path):
    """Published snapshots, non-contacting trials and a simulated inbound call only."""
    from concurrent.futures import ThreadPoolExecutor
    import json
    from unittest.mock import AsyncMock

    access = {"9"}
    app = FastAPI()
    service = Service(
        store,
        gateway=SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(result=0))),
        source=None,
        accounts=lambda: [],
        track=None,
        vault=Vault(tmp_path, base64.b64encode(secrets.token_bytes(32))),
        speech=FakeNLS(),
        device_key="",
        notify=lambda *_: False,
        console_url="https://example.invalid",
        authorize=lambda _: False,
        workstation_access=access.__contains__,
        hold=lambda: False,
    )
    app.state.voice = service
    app.include_router(router(lambda _: SimpleNamespace(actor_id="9"), lambda *_: True))
    endpoint = "wss://testserver/voice/v1/local"
    path = "/internal/v1/admin/ai-service/"
    with TestClient(app, client=("100.90.20.1", 51388)) as client:

        def invoke(op, **payload):
            reply = client.post(path + op, json=payload)
            assert reply.status_code == 200
            return reply.json()["data"]

        code = invoke("pair")["code"]
        with client.websocket_connect(endpoint) as ws:
            ws.send_text("PAIR " + code)
            _, key = ws.receive_text().split()
        draft = invoke("draft", knowledge=Knowledge(address=SITE, hours="上午", phone="00000000").model_dump())
        version = draft["id"]
        invoke("publish", id=version, revision=0)
        assert client.post(path + "labtry", json={"text": "几点开门", "published": version}).status_code == 409

        def connect(ws, mode):
            ws.send_text(mode + " " + key)
            assert ws.receive_text() == "READY"
            manifest = json.loads(ws.receive_text().removeprefix("BOOK "))
            assert manifest["version"] == version
            ws.send_text("KBREADY " + version)
            assert ws.receive_text() == "KBOK " + version
            return manifest["items"][1]["ref"]

        def reply(ws, ref):
            q = json.loads(ws.receive_text().removeprefix("SEARCH "))
            assert q["query"] == "营业时间"
            ws.send_text("HITS " + json.dumps(dict(version=version, id=q["id"], refs=[ref])))

        # A retrieval-only connection works before the phone and recording configuration is ready.
        with client.websocket_connect(endpoint) as ws:
            ref = connect(ws, "LABTEST")
            assert invoke("signal")["lab"]["preview"]
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(invoke, "labtry", text="几点开门", published=version)
                reply(ws, ref)
                assert pending.result(timeout=4)["reply"] == "上午"
            ws.send_text("a" * 16 + " RING " + PHONE)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        assert store.status()["calls"] == []

        invoke("settings", config=Settings(notify_id="ou_example").model_dump(), revision=1)
        with client.websocket_connect(endpoint) as ws:
            ref = connect(ws, "LAB")
            assert not invoke("signal")["lab"]["preview"]
            tag = uid()[:16] + " "
            ws.send_text(tag + "RING " + PHONE)
            assert ws.receive_text() == tag + "ANSWER"
            ws.send_text(tag + "RATE 8000")
            ws.send_text(tag + "ACTIVE")
            assert ws.receive_text().startswith(tag + "SAY 1 ")
            ws.send_text(tag + "FINAL 几点开门")
            assert ws.receive_text() == tag + "STOP"
            reply(ws, ref)
            assert ws.receive_text().endswith(" 上午")
            ws.send_text(tag + "END")
            ws.send_text("PING")
            assert ws.receive_text() == "PONG"
            changed = invoke("draft", knowledge=Knowledge(address=SITE, hours="下午", phone="00000000").model_dump())
            invoke("publish", id=changed["id"], revision=2)
            assert ws.receive_text() == "PAUSE"
            assert invoke("signal")["lab"]["state"] == "paused"
            ws.send_text(tag + "RING " + PHONE)
            ws.send_text("PING")
            assert ws.receive_text() == "PONG"
        calls = store.status()["calls"]
        assert len(calls) == 1 and calls[0]["direction"] == "TRIAL"
