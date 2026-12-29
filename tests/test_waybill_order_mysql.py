"""Real local MySQL, two human channels and a fake carrier transport."""
from __future__ import annotations

import asyncio
import os
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent.orchestration.models import Actor, ActorType
from agent.waybill_order.carrier import Estimate, Readback
from agent.waybill_order.contract import Caller, OrderError
from agent.waybill_order.quotes import project
from agent.waybill_order.store import Orders
from agent.waybill_order.workflow import Workflow
from tests.test_manual_waybill_edit_mysql import seed
from tests.test_waybill_platform_link_mysql import repository  # noqa: F401
from tests.test_waybill_source_coverage_mysql import database, manual_repository  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")
ROOT = Path(__file__).resolve().parents[1]
P = Caller("person-a", Actor(ActorType.CONSOLE_ADMIN, "7", ("admin",), authenticated_by="mysql_admin_session"), "console")
F = Caller("person-a", Actor(ActorType.FEISHU_USER, "ou_test", ("admin",), authenticated_by="feishu_admin_binding"),
           "feishu", "chat-test", "card-test")
FIELDS = {"receiver_name": "测试收件人", "receiver_phone": "13800000000", "receiver_address": "测试市测试区虚构街一号",
          "sender_name": "测试寄件", "sender_phone": "13900000000", "sender_address": "测试发件地址",
          "payment_method": "寄付", "goods_name_lines": "样品",
          "quantity_lines": "2", "package_type_lines": "箱", "volume_m3": "0.1", "weight_kg": "10"}


def rid():
    return str(uuid4())


@pytest.fixture
def store(repository):  # noqa: F811
    if (os.environ.get("AGENT_DB_HOST"), os.environ.get("AGENT_DB_PORT")) != ("127.0.0.1", "33330"):
        pytest.fail("the order workflow requires an isolated loopback database")

    @contextmanager
    def cursor():
        with repository.connect() as db, db.cursor() as cur:
            yield cur

    with cursor() as cur:
        for sql in (ROOT / "agent/migrations/142_waybill_orders.sql").read_text(encoding="utf8").split(";"):
            if sql.strip():
                cur.execute(sql)
    return Orders(cursor)


class Quoter:
    calls = 0
    price = "12.30"
    lines = ()

    async def fetch(self, caller, inputs, request_id):
        self.calls += 1
        data = {"yunda": {"status": "success", "quotes": [
            {"label": "韵达派送（一口价）", "delivery_method": "派送", "site_name": "测试站", "amount": self.price}],
            "delivery_notices": {"派送": {"scope": "ticket", "lines": list(self.lines), "site": "测试站"}}},
            "ronghui": {"status": "failed", "error": "测试未覆盖"},
            "best": {"status": "failed", "error": "缺少网点"}}
        return {"binding": "gen1", "accounts": {"yunda": "acct"}, "providers": project(data),
                "at": "2026-01-01T00:00:00+00:00", "invocation_id": request_id, "volume_defaulted": False}

    async def check(self, result):
        assert result["binding"] == "gen1"


class Platform:
    count = 0
    lookups = 0
    lost = False
    number = "8000000001"
    confirmed = True
    final = "12.30"
    submitted = None
    billed = None

    async def final_price(self, request):
        return Estimate(request.account, request.fingerprint, self.final,
                        tuple(request.offer["surcharges"]), request.offer["site"], "test-calc")

    async def submit(self, request, estimate):
        assert estimate.fingerprint == request.fingerprint
        self.count += 1
        self.submitted = request.attempt
        await asyncio.sleep(.02)
        if self.lost:
            raise TimeoutError
        return self.number

    async def lookup(self, request, number):
        self.lookups += 1
        if not self.confirmed:
            return None
        return Readback("yunda", request.account, self.number, request.fingerprint, "test-verified",
                        self.final if self.billed is None else self.billed, self.submitted)


async def authorized(caller, action):
    if caller.person_id != P.person_id:
        raise OrderError('身份不同。')


async def prepare(store, manual_id=None):
    quoter, port = Quoter(), Platform()
    w = Workflow(store, quoter, {"yunda": port}, authorized, None)
    draft = await w.run(P, {"action": "start", "fields": FIELDS, "manual_id": manual_id}, rid())
    store.bind_card(F, draft["id"], F.message_id)
    ref = {"id": draft["id"], "version": 1}
    quote = await w.run(P, {**ref, "action": "quote", "fields": FIELDS}, rid())
    assert quote["providers"][2]["error"] == "缺少网点"
    offer = quote["providers"][1]["offers"][0]["id"]
    selected = await w.run(F, {**ref, "version": quote["version"], "action": "select", "offer": offer}, rid())
    assert selected["can_confirm"], selected
    confirm = {**ref, "version": selected["version"], "action": "confirm", "offer": offer}
    return SimpleNamespace(service=w, quotes=quoter, carrier=port, confirm=confirm)


def test_human_browser_prefill_only_reads_current_valid_selection(store):
    async def run():
        case = await prepare(store)
        params = {**case.confirm, "action": "prefill"}
        before = store.read(P, params["id"])
        quotes = case.quotes.calls
        result = await case.service.run(P, params, rid())
        assert result["platform"] == case.service.view(before)["prefill_platform"] == "yunda"
        assert result["fields"] == {k: v for k, v in FIELDS.items()
                                    if k not in {"package_type_lines", "payment_method", "sender_address"}}
        assert set(result) == {"id", "version", "offer", "platform", "fields"}
        for caller, patch in [(P, {"version": 1}), (P, {"offer": rid()}), (F, {}), (replace(P, person_id="other"), {})]:
            with pytest.raises(OrderError):
                await case.service.run(caller, {**params, **patch}, rid())
        assert store.read(P, params["id"]) == before and case.quotes.calls == quotes and not case.carrier.count
        changed = store.commit(P, dict(before, financial_review=True), "save", rid())
        assert not case.service.view(changed)["prefill_platform"]
        with pytest.raises(OrderError):
            await case.service.run(P, {**params, "version": changed["version"]}, rid())
        assert not case.carrier.count
    asyncio.run(run())


@pytest.mark.parametrize("changed", ["account", "draft"])
def test_prefill_rechecks_binding_and_version_after_account_lookup(store, changed):
    async def run():
        case = await prepare(store)
        params = {**case.confirm, "action": "prefill"}

        async def check(quote):
            assert quote["accounts"] == {"yunda": "acct"}
            if changed == "account":
                raise OrderError("报价账号已变化")
            row = store.read(P, params["id"])
            store.commit(P, dict(row, selected="", phase="draft"), "save", rid())

        case.quotes.check = check
        with pytest.raises(OrderError):
            await case.service.run(P, params, rid())
        assert not case.carrier.count
    asyncio.run(run())


def test_simultaneous_confirm_and_no_new_boyi_row(store):
    async def run():
        case = await prepare(store)
        results = await asyncio.gather(*(case.service.run(user, case.confirm, rid()) for user in (P, F)),
                                       return_exceptions=True)
        assert len([r for r in results if isinstance(r, OrderError)]) == 1, results
        row = store.read(P, case.confirm["id"])
        assert row["phase"] == "issued" and row["receipt"]["number"] == case.carrier.number
        assert case.carrier.count == 1 and case.carrier.lookups == 1
        with store.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM boyi_waybills")
            assert cur.fetchone()["n"] == 0
            cur.execute("SELECT action FROM waybill_order_events ORDER BY revision")
            assert [r["action"] for r in cur.fetchall()].count("submit") == 1
        with pytest.raises(OrderError):
            await case.service.run(P, case.confirm, rid())
        assert case.carrier.count == 1
    asyncio.run(run())


@pytest.mark.parametrize("change", ["price", "surcharge", "final"])
def test_change_invalidates_both_channels_and_forces_new_quotes(store, change):
    async def run():
        c = await prepare(store)
        if change == "surcharge":
            c.quotes.lines = ("新增一条文字提示",)
        elif change == "price":
            c.quotes.price = "0"
        else:
            c.carrier.final = "18.20"
        state = await c.service.run(F, c.confirm, rid())
        assert state["phase"] == "quoted" and state["changed"] and not state["selected"]
        assert c.quotes.calls == (3 if change == "final" else 2)
        assert len(state["providers"]) == 3
        assert not state["providers"][2]["offers"] and not state["can_confirm"]
        if change == "price":
            assert state["providers"][1]["offers"][0]["amount"] == "0"
        with pytest.raises(OrderError):
            await c.service.run(P, c.confirm, rid())
        assert c.carrier.count == 0
    asyncio.run(run())


def test_unknown_only_lookups_across_restart(store):
    async def run():
        c = await prepare(store)
        c.carrier.lost, c.carrier.confirmed = True, False
        result = await c.service.run(P, c.confirm, rid())
        assert result["phase"] == "unknown"
        w = Workflow(Orders(store.cursor), c.quotes, {"yunda": c.carrier}, authorized, None)
        with pytest.raises(OrderError):
            await w.run(P, {**c.confirm, "version": result["version"], "action": "quote", "fields": FIELDS}, rid())
        check = {"id": result["id"], "action": "reconcile"}
        for found in (False, True, True):
            c.carrier.confirmed = found
            result = await w.run(F, {**check, "version": result["version"]}, rid())
            assert result["phase"] == ("issued" if found else "unknown")
        assert c.carrier.count == 1 and c.carrier.lookups == 2
    asyncio.run(run())


def test_manual_link_only_no_amount_change(store, repository):  # noqa: F811
    async def run():
        row = seed(repository, **{k: v for k, v in FIELDS.items() if k not in {"weight_kg", "volume_m3"}})
        c = await prepare(store, row["id"])
        final = await c.service.run(P, c.confirm, rid())
        assert final["phase"] == "issued", final
        with store.cursor() as cur:
            cur.execute("SELECT linked_waybill_no,freight_fee FROM boyi_waybills WHERE id=%s", (row["id"],))
            saved = cur.fetchone()
            assert saved["linked_waybill_no"] == c.carrier.number and float(saved["freight_fee"]) == 20
            cur.execute("SELECT count(*) AS n FROM boyi_waybill_edit_logs")
            assert cur.fetchone()["n"] == 1
        assert c.carrier.count == 1
    asyncio.run(run())


def test_wrong_person_forwarded_card_and_stale_permission(store):
    async def run():
        c = await prepare(store)
        for user in (replace(F, chat_id="elsewhere"), replace(F, message_id="other"), replace(P, person_id="other")):
            with pytest.raises(OrderError):
                await c.service.run(user, c.confirm, rid())
        with pytest.raises(OrderError):
            store.read(replace(P, person_id="other"), c.confirm["id"])
        assert c.carrier.count == 0
    asyncio.run(run())


def _seed_original(repository, **changes):
    source = {k: v for k, v in FIELDS.items() if k not in {"weight_kg", "volume_m3"}}
    return seed(repository, **{**source, **changes})


def test_manual_conflicts_before_submit_and_reopen_same_record(store, repository):  # noqa: F811
    async def run():
        row = _seed_original(repository)
        c = await prepare(store, row["id"])
        # A legacy same-second edit can leave the timestamp unchanged.
        with store.cursor() as cur:
            cur.execute("UPDATE boyi_waybills SET cod_amount='99.00' WHERE id=%s", (row["id"],))
        result = await c.service.run(P, c.confirm, rid())
        assert result["phase"] == "failed" and "原博益单" in result["message"] and not result["confirmed_at"]
        assert c.carrier.count == 0
        start = {"action": "start", "fields": FIELDS, "manual_id": row["id"]}
        latest = await c.service.run(P, start, rid())
        assert latest["id"] == result["id"]
        prices = await c.service.run(P, {"action": "quote", "id": latest["id"], "version": latest["version"],
                                         "fields": FIELDS, "financial_review": False}, rid())
        offer = prices["providers"][1]["offers"][0]["id"]
        selected = await c.service.run(P, {"action": "select", "id": latest["id"], "version": prices["version"],
                                           "offer": offer}, rid())
        assert not selected["can_confirm"] and "代收" in selected["blocked"]
        with pytest.raises(OrderError):
            await c.service.run(P, {**c.confirm, "version": selected["version"], "offer": offer}, rid())
        assert c.carrier.count == 0
        with store.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM waybill_order_sessions WHERE manual_id=%s", (row["id"],))
            assert cur.fetchone()["n"] == 1
            cur.execute("SELECT count(*) AS n FROM waybill_order_events WHERE action='submit'")
            assert cur.fetchone()["n"] == 0
    asyncio.run(run())


def test_manual_sender_packaging_and_original_state_must_match(store, repository):  # noqa: F811
    async def run():
        row = _seed_original(repository, insurance_amount="200")
        w = Workflow(store, Quoter(), {"yunda": Platform()}, authorized, None)
        for key, value in (("sender_name", "另一寄件人"), ("sender_phone", "13300000000"),
                           ("sender_address", "另一地址"), ("package_type_lines", "袋"),
                           ("payment_method", "到付"), ("receipt_required", True)):
            with pytest.raises(OrderError, match="不一致"):
                await w.run(P, {"action": "start", "fields": {**FIELDS, key: value}, "manual_id": row["id"]}, rid())
        saved = await w.run(P, {"action": "start", "fields": FIELDS, "manual_id": row["id"]}, rid())
        assert store.read(P, saved["id"])["manual_review"]
        store.bind_card(F, saved["id"], F.message_id)
        with pytest.raises(OrderError, match="原博益单"):
            await w.run(F, {"action": "save", "fields": {}, "id": saved["id"], "version": 1}, rid())
        with pytest.raises(OrderError, match="原单"):
            await w.run(P, {"action": "recognize", "id": saved["id"], "version": 1, "image": "abcd"}, rid())
    asyncio.run(run())


def test_platform_receipt_survives_conflict_and_recovers_link_only(store, repository):  # noqa: F811
    async def run():
        row = _seed_original(repository)
        other = _seed_original(repository, receiver_name="另一票")
        c = await prepare(store, row["id"])
        with store.cursor() as cur:
            cur.execute("UPDATE boyi_waybills SET linked_platform='yunda', linked_waybill_no=%s WHERE id=%s",
                        (c.carrier.number, other["id"]))
        pending = await c.service.run(P, c.confirm, rid())
        assert pending["phase"] == "link_pending" and pending["receipt"]["number"] == c.carrier.number
        with store.cursor() as cur:
            cur.execute("SELECT linked_waybill_no FROM boyi_waybills WHERE id=%s", (row["id"],))
            assert not cur.fetchone()["linked_waybill_no"]
            # Simulate an operator resolving the conflict, never an automatic rebind.
            cur.execute("UPDATE boyi_waybills SET linked_platform='', linked_waybill_no='' WHERE id=%s", (other["id"],))
        status = await c.service.run(F, {"action": "reconcile", "id": pending["id"], "version": pending["version"]}, rid())
        assert status["phase"] == "issued"
        reopened = await c.service.run(P, {"action": "start", "fields": FIELDS, "manual_id": row["id"]}, rid())
        assert reopened["id"] == status["id"] and reopened["receipt"] == pending["receipt"]
        assert c.carrier.count == c.carrier.lookups == 1
        with store.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM boyi_waybill_edit_logs")
            assert cur.fetchone()["n"] == 1
    asyncio.run(run())



def test_timeout_matching_addresses_alone_never_identify_an_original_order(store):
    async def run():
        c = await prepare(store)
        c.carrier.lost = True
        state = await c.service.run(P, c.confirm, rid())
        attempt = c.carrier.submitted
        assert state["phase"] == "unknown" and attempt
        for evidence in (None, rid(), attempt):
            c.carrier.submitted = evidence
            state = await c.service.run(F, {"action": "reconcile", "id": state["id"], "version": state["version"]}, rid())
            assert state["phase"] == ("issued" if evidence == attempt else "unknown")
            assert bool(state.get("receipt")) == (evidence == attempt)
        assert c.carrier.count == 1 and c.carrier.lookups == 3
    asyncio.run(run())


def test_live_submit_preserves_carrier_number_during_concurrent_reconciliation(store):
    async def run():
        c = await prepare(store)
        started, finish = asyncio.Event(), asyncio.Event()
        submit = c.carrier.submit

        async def wait_for_response(request, estimate):
            started.set()
            await asyncio.wait_for(finish.wait(), 5)
            return await submit(request, estimate)

        c.carrier.submit = wait_for_response
        task = asyncio.create_task(c.service.run(P, c.confirm, rid()))
        try:
            await asyncio.wait_for(started.wait(), 5)
            pending = store.read(P, c.confirm["id"])
            result = await c.service.run(F, {"action": "reconcile", "id": pending["id"],
                                             "version": pending["version"]}, rid())
            assert result["phase"] == "submitting" and result["version"] == pending["version"]
            assert c.carrier.lookups == 0
        finally:
            finish.set()
            final = await task
        saved = store.read(P, final["id"])
        assert saved["phase"] == "issued"
        assert saved["reported_number"] == saved["receipt"]["number"] == c.carrier.number
        assert c.carrier.count == c.carrier.lookups == 1
    asyncio.run(run())


def test_issued_price_is_read_back_not_guessed_from_previous_quote(store):
    async def run():
        c = await prepare(store)
        c.carrier.billed = ""
        missing = await c.service.run(P, c.confirm, rid())
        assert missing["phase"] == "unknown" and "receipt" not in missing
        c.carrier.billed = "0"
        issued = await c.service.run(F, {"action": "reconcile", "id": missing["id"], "version": missing["version"]}, rid())
        assert issued["receipt"]["system_price"] == "0" and issued["phase"] == "issued"
        assert issued["changed"] and "¥12.30" in issued["message"] and "人工核对" in issued["message"]
        assert c.carrier.count == 1 and c.carrier.lookups == 2
    asyncio.run(run())
