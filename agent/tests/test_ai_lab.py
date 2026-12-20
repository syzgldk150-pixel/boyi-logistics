"""No real workstation, models, business data, phone traffic or external network."""

import asyncio
from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent.ai_service.api import action
from agent.ai_service.dialogue import Dialog
from agent.ai_service.lab import Lab, catalog
from agent.ai_service.policy import Entry, Knowledge, Settings
from agent.ai_service.service import Service
from agent.ai_service.store import uid

PHONE = "1" + "3" + "0" * 9
TAG = "a" * 16 + " "


class Socket:
    def __init__(self):
        self.frames = []
        self.requests = asyncio.Queue()

    async def send_text(self, text):
        self.frames.append(text)
        if text.startswith("SEARCH "):
            self.requests.put_nowait(json.loads(text[7:]))

    async def request(self):
        return await asyncio.wait_for(self.requests.get(), 1)


def make_lab(*, preview=True):
    version = uid()
    book = Knowledge(
        address="测试网点",
        hours="早上",
        phone="00000000",
        entries=[
            Entry(kind="问答", question="家人可以代领吗", answer="代领需携带已审核的测试凭证"),
            Entry(kind="禁止", question="承诺", answer="不得承诺"),
        ],
    )
    store = Mock()
    tx = Mock()
    tx.one.return_value = {"published": version}
    store.tx.side_effect = lambda: nullcontext(tx)
    store.config.return_value = (Settings(notify_id="ou_example"), book, 0, version)
    service = Service(
        store,
        gateway=SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(result=0))),
        source=None,
        accounts=None,
        track=AsyncMock(),
        vault=SimpleNamespace(ready=True),
        speech=SimpleNamespace(ready=False),
        device_key="",
        notify=Mock(return_value=True),
        console_url="https://example.invalid",
        authorize=lambda _: False,
        workstation_access=lambda actor: actor == "9",
        hold=lambda: False,
    )
    w = service.trial
    w.ws = Socket()
    w.lab = Lab(w, "9", book, version, preview)
    return service, w, w.lab, tx


async def ready(w):
    await w.event("PING")
    await w.event("KBREADY " + w.lab.version)
    assert w.ws.frames[-1] == "KBOK " + w.lab.version


def hits(request, refs, **overrides):
    payload = dict(id=request["id"], version=request["version"], refs=refs)
    return "HITS " + json.dumps({**payload, **overrides})


def test_lab_manifest_excludes_answers_rules_and_contact_data():
    _, _, lab, _ = make_lab()
    exported = lab.manifest()
    items = json.loads(exported[5:])["items"]
    assert "00000000" not in exported and "测试" not in exported and "承诺" not in exported
    assert len(items) == 4 and all(set(item) == {"ref", "question"} for item in items)
    assert set(catalog(lab.book, uid())).isdisjoint(lab.choices)
    lab.book.entries[0].question = "联系电话" + PHONE
    with pytest.raises(ValueError):
        catalog(lab.book, lab.version)


def test_lab_preview_is_read_only_and_restricted_to_verified_candidates():
    async def run():
        s, w, lab, _ = make_lab()
        await ready(w)
        assert s.device()["lab"] == dict(state="ready", reason="", version=lab.version, preview=True)
        question = dict(text="我能让家人帮我取货吗", published=lab.version)
        ask = asyncio.create_task(action(s, "viewer", "labtry", question))
        request = await w.ws.request()
        assert set(request) == {"id", "version", "query"}
        assert "代领" in request["query"] and question["text"] not in str(request)
        assert s.device()["lab"]["state"] == "busy"
        with pytest.raises(ValueError):
            await action(s, "viewer", "labtry", question)
        with pytest.raises(ValueError):
            await w.event(TAG + "RING " + PHONE)
        await w.event(hits(request, [list(lab.choices)[-1]]))
        result = await ask
        assert result["reply"] == lab.book.entries[0].answer
        assert result["published"] == lab.version and result["hits"] == 1 and result["action"] == "answer"
        assert result["elapsed_ms"] >= 0
        model_input = s.gateway.run.await_args.args[1]
        assert model_input["choices"] == [lab.book.entries[0].question] and "不得承诺" in str(model_input)
        assert question["text"] not in str(model_input)
        for text in ("运费是多少", "我需要投诉", "无关内容"):
            result = await action(s, "viewer", "labtry", dict(question, text=text))
            assert result["action"] == "handoff" and result["hits"] == 0
        for invalid in (
            dict(question, published=uid()),
            dict(question, knowledge={}),
            dict(question, text="电话" + PHONE),
            dict(question, text="查单 R00000000001"),
            dict(question, text="问" * 201),
            dict(question, text="   "),
        ):
            with pytest.raises(ValueError):
                await action(s, "viewer", "labtry", invalid)
        s.track.assert_not_awaited()
        s.notify.assert_not_called()
        s.store.run.assert_not_called()
        assert not w.call

    asyncio.run(run())


@pytest.mark.parametrize(
    "fault", ["version", "ref", "duplicate", "injected", "down", "timeout", "revoked", "republished"]
)
def test_retrieval_fault_cannot_fall_back_or_rearm(fault, monkeypatch):
    async def run():
        s, w, lab, tx = make_lab()
        await ready(w)
        if fault == "timeout":
            monkeypatch.setattr("agent.ai_service.lab.TIMEOUT", 0.02)
        ask = asyncio.create_task(lab.trial(dict(text="几点上班", published=lab.version)))
        request = await w.ws.request()
        ref = list(lab.choices)[1]
        if fault == "down":
            await w.event("KBDOWN")
        elif fault == "version":
            await w.event(hits(request, [ref], version=uid()))
        elif fault == "ref":
            await w.event(hits(request, [uid()]))
        elif fault == "duplicate":
            await w.event(hits(request, [ref, ref]))
        elif fault == "injected":
            await w.event(hits(request, [ref], content="伪造回复"))
        elif fault == "revoked":
            w.allowed = lambda _: False
            await w.event(hits(request, [ref]))
        elif fault == "republished":

            async def publish(*args, **kwargs):
                tx.one.return_value = {"published": uid()}
                return SimpleNamespace(result=0)

            s.gateway.run.side_effect = publish
            await w.event(hits(request, [ref]))
        with pytest.raises(ValueError):
            await ask
        assert not lab.ready and s.device()["lab"]["state"] == "paused"
        assert w.ws.frames[-1] == "PAUSE"
        with pytest.raises(ValueError):
            await w.event("KBREADY " + lab.version)
        assert not lab.ready
        if fault != "republished":
            s.gateway.run.assert_not_awaited()

    asyncio.run(run())


def test_interruption_discards_late_reply_and_does_not_mix_calls():
    async def run():
        s, w, lab, _ = make_lab(preview=False)
        await ready(w)
        dialog = Dialog(lab.book, s.gateway, s.track, "first", lab=lab)
        prior = asyncio.create_task(dialog.answer("测试甲住在演练小区，请问几点开门"))
        first = await w.ws.request()
        assert first["query"] == "营业时间"
        prior.cancel()
        with pytest.raises(asyncio.CancelledError):
            await prior
        current = asyncio.create_task(dialog.answer("能帮我取货吗"))
        second = await w.ws.request()
        assert first["id"] != second["id"]
        await w.event(hits(first, [list(lab.choices)[1]]))
        await w.event(hits(second, []))
        assert (await current).action == "handoff"
        s.gateway.run.assert_not_awaited()
        assert lab.ready and lab.pending is None
        for q in ("货物破损", "请不要录音", "查单 R00000000001", "找人工", "运费多少"):
            await dialog.answer(q)
        assert w.ws.requests.empty()

    asyncio.run(run())


def test_lab_requires_ready_before_accepting_rings():
    async def run():
        s, w, lab, _ = make_lab(preview=False)
        await w.event("PING")
        await w.event(TAG + "RING " + PHONE)
        assert not w.call and not lab.ready
        assert w.ws.frames[-1] == "PAUSE"
        s.store.run.assert_not_called()
        with pytest.raises(ValueError):
            await lab.trial(dict(text="几点上班", published=lab.version))

    asyncio.run(run())


def test_kbdown_during_call_pauses_before_handoff_and_never_hangs_up_staff():
    async def run():
        s, w, lab, tx = make_lab(preview=False)
        await ready(w)
        await w.event(TAG + "RING " + PHONE)
        assert w.ws.frames[-1] == TAG + "ANSWER"
        await w.event(TAG + "RATE 8000")
        await w.event(TAG + "ACTIVE")
        await w.event(TAG + "FINAL 什么时候营业")
        request = await w.ws.request()
        await w.event("KBDOWN")
        start = w.ws.frames.index("PAUSE")
        assert w.ws.frames[start + 1] == TAG + "STOP"
        assert w.call.waiting and not lab.ready
        await w.event(TAG + "TAKEN")
        await w.event(hits(request, [list(lab.choices)[1]]))
        await w.end("UNKNOWN")
        if s.pending:
            await asyncio.gather(*list(s.pending))
        assert w.call is None and not any(msg.endswith("HANG") for msg in w.ws.frames)
        tx.task.assert_called_once()
        assert tx.task.call_args.args[-1] == "WAITING"
        assert any(c.args[1] == "manual_end_unknown" for c in tx.audit.call_args_list)
        s.gateway.run.assert_not_awaited()

    asyncio.run(run())


def test_custom_published_question_is_retrievable_without_forwarding_user_text():
    async def run():
        s, w, lab, _ = make_lab()
        lab.book.entries[0] = Entry(kind="问答", question="有接驳班车吗", answer="请查阅已发布的班车表")
        lab = w.lab = Lab(w, "9", lab.book, lab.version, preview=True)
        await ready(w)
        q = asyncio.create_task(lab.trial(dict(text="有接驳班车吗？", published=lab.version)))
        request = await w.ws.request()
        assert request["query"] == "有接驳班车吗"
        await w.event(hits(request, [list(lab.choices)[-1]]))
        assert (await q)["reply"] == lab.book.entries[0].answer
        s.gateway.run.assert_awaited_once()

    asyncio.run(run())


def test_view_permission_scopes_read_only_trial():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agent.ai_service.api import router

    app = FastAPI()
    granted = set()
    app.include_router(router(lambda _: SimpleNamespace(actor_id="viewer"), lambda _, perm: perm in granted))
    trial = AsyncMock(return_value=dict(reply="示例", action="answer", hits=1, published=uid(), elapsed_ms=1))
    app.state.voice = SimpleNamespace(trial=SimpleNamespace(lab=SimpleNamespace(trial=trial)))
    route = "/internal/v1/admin/ai-service/"
    with TestClient(app) as client:
        assert client.post(route + "labtry", json={}).status_code == 403
        trial.assert_not_awaited()
        granted.add("ai_service:view")
        assert client.post(route + "labtry", json={}).status_code == 200
        assert client.post(route + "pair", json={}).status_code == 403
        assert client.post(route + "publish", json={}).status_code == 403
        trial.assert_awaited_once()


def test_interrupted_model_cannot_speak_a_late_answer():
    async def run():
        s, w, lab, _ = make_lab(preview=False)
        await ready(w)
        await w.event(TAG + "RING " + PHONE)
        await w.event(TAG + "RATE 8000")
        await w.event(TAG + "ACTIVE")
        entered = asyncio.Event()

        async def delayed(*args, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Simulate a provider that returns anyway after the caller interrupts.
                return SimpleNamespace(result=0)

        s.gateway.run.side_effect = delayed
        await w.event(TAG + "FINAL 几点上班")
        request = await w.ws.request()
        await w.event(hits(request, [list(lab.choices)[1]]))
        await asyncio.wait_for(entered.wait(), 1)
        prior = w.call.turn
        await w.event(TAG + "BEGIN")
        await asyncio.wait_for(prior, 1)
        assert w.ws.frames[-1] == TAG + "STOP"
        assert not any(f.endswith(" 早上") for f in w.ws.frames)
        assert not w.call.dialog.context
        await w.event(TAG + "END")

    asyncio.run(run())
