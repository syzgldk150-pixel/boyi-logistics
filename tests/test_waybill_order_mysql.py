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
from agent.waybill_order.carrier import Estimate, NotIssued, Readback
from shared.waybill_links import MANUAL_WAYBILL_EDIT_FIELDS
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
          "delivery_method": "送货", "destination_site": "示例县", "payment_method": "寄付", "goods_name_lines": "样品",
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

    async def fetch(self, caller, inputs, request_id, *, progress=None):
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


def manual_form(**overrides):
    row = {k: FIELDS.get(k, "") for k in MANUAL_WAYBILL_EDIT_FIELDS}
    row.update(open_date="2026/10/13", freight_fee="0.00", weight_volume="10kg / 0.1m³", receipt_required="0")
    return {**row, **overrides}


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
    assert selected["can_estimate"] and not selected["can_confirm"], selected
    estimate = await w.run(P, {**ref, "version": selected["version"], "action": "estimate", "offer": offer}, rid())
    assert estimate["can_confirm"] and estimate["final"]["amount"] == port.final, estimate
    confirm = {**ref, "version": estimate["version"], "action": "confirm", "offer": offer}
    if not manual_id:
        confirm.update(manual=manual_form(), auto_print=True)
    return SimpleNamespace(service=w, quotes=quoter, carrier=port, confirm=confirm)


def test_human_browser_prefill_only_reads_current_valid_selection(store):
    async def run():
        case = await prepare(store)
        params = {**{k: case.confirm[k] for k in ("version", "id", "offer")}, "action": "prefill"}
        before = store.read(P, params["id"])
        quotes = case.quotes.calls
        result = await case.service.run(P, params, rid())
        assert result["platform"] == case.service.view(before)["prefill_platform"] == "yunda"
        assert result["fields"] == {k: v for k, v in FIELDS.items()
                                    if k not in {"package_type_lines", "payment_method", "sender_address", "delivery_method", "destination_site"}}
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
        params = {**{k: case.confirm[k] for k in ("version", "id", "offer")}, "action": "prefill"}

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


def test_simultaneous_confirm_saves_exactly_one_boyi_row(store):
    async def run():
        case = await prepare(store)
        results = await asyncio.gather(*(case.service.run(user, case.confirm, rid()) for user in (P, P)),
                                       return_exceptions=True)
        assert len([r for r in results if isinstance(r, OrderError)]) == 1, results
        row = store.read(P, case.confirm["id"])
        assert row["phase"] == "issued" and row["receipt"]["number"] == case.carrier.number
        assert case.carrier.count == 1 and case.carrier.lookups == 1
        with store.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM boyi_waybills")
            assert cur.fetchone()["n"] == 1
            cur.execute("SELECT waybill_no,freight_fee,transfer_fee,open_date,destination_site FROM boyi_waybills")
            saved = cur.fetchone()
            assert saved["waybill_no"] == row["manual_number"] and saved["destination_site"] == "示例县"
            assert str(saved["open_date"]) == "2026-10-13" and saved["freight_fee"] == "0.00" and saved["transfer_fee"] == ""
            cur.execute("SELECT action FROM waybill_order_events ORDER BY revision")
            assert [r["action"] for r in cur.fetchall()].count("submit") == 1
        with pytest.raises(OrderError):
            await case.service.run(P, case.confirm, rid())
        assert case.carrier.count == 1
    asyncio.run(run())


def test_selected_platform_only_reprices_and_requires_fresh_confirmation(store):
    async def run():
        c = await prepare(store)
        c.carrier.final = "18.20"
        state = await c.service.run(P, c.confirm, rid())
        assert state["phase"] == "selected" and state["changed"] and state["selected"]
        assert state["final"]["amount"] == "18.20" and state["can_confirm"]
        assert c.quotes.calls == 1 and not c.carrier.count
        assert not state["manual_id"]
        with pytest.raises(OrderError):
            await c.service.run(P, c.confirm, rid())
        issued = await c.service.run(P, {**c.confirm, "version": state["version"]}, rid())
        assert issued["receipt"]["system_price"] == "18.20" and not issued["changed"]
        assert issued["preview_id"] == issued["manual_id"] and c.carrier.count == 1
        refresh = await c.service.run(P, {"action": "status", "id": state["id"]}, rid())
        assert "preview_id" not in refresh
    asyncio.run(run())


def test_actual_quantity_change_invalidates_only_final_price(store):
    async def run():
        case = await prepare(store)
        confirm = case.confirm
        revised = await case.service.run(P, {"action": "save", "id": confirm["id"], "version": confirm["version"],
                                             "fields": dict(FIELDS, quantity_lines="100")}, rid())
        assert revised["selected"] == confirm["offer"] and revised["can_estimate"]
        assert not revised["can_confirm"] and "final" not in revised
        with pytest.raises(OrderError, match="实际资料核价"):
            await case.service.run(P, {**confirm, "version": revised["version"]}, rid())
        case.carrier.final = "19.00"
        final = await case.service.run(P, {"action": "estimate", "id": confirm["id"], "version": revised["version"],
                                          "offer": confirm["offer"]}, rid())
        assert final["can_confirm"] and final["final"]["amount"] == "19.00"
        assert final["fields"]["quantity_lines"] == "100" and case.quotes.calls == 1
        assert case.carrier.count == 0 and not final["manual_id"]

    asyncio.run(run())


def test_manual_failure_or_unverified_commit_never_submits(store, monkeypatch):
    async def run():
        c = await prepare(store)
        bad = {**c.confirm, "manual": manual_form(quantity_lines="100")}
        failed = await c.service.run(P, bad, rid())
        assert failed["phase"] == "failed" and not c.carrier.count
        with store.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM boyi_waybills")
            assert cur.fetchone()["n"] == 0
        c = await prepare(store)
        commit = store.commit

        def lost(*args, **kw):
            result = commit(*args, **kw)
            if kw.get("manual"):
                raise TimeoutError
            return result
        monkeypatch.setattr(store, "commit", lost)
        with pytest.raises(OrderError):
            await c.service.run(P, c.confirm, rid())
        saved = store.read(P, c.confirm["id"])
        assert saved["manual_id"] and not c.carrier.count and saved["phase"] == "checking"
    asyncio.run(run())


def test_definitive_rejection_keeps_boyi_number_and_allows_a_fresh_choice(store):
    async def run():
        c = await prepare(store)

        async def reject(request, estimate):
            assert request.boyi_number and request.boyi_number.startswith("BY")
            assert store.read(P, c.confirm["id"])["manual_number"] == request.boyi_number
            raise NotIssued(account=request.account, attempt=request.attempt, reference="refused", no_reservation=True)
        c.carrier.submit = reject
        state = await c.service.run(P, c.confirm, rid())
        assert state["phase"] == "failed" and state["manual_id"] and not state["selected"]
        quoted = await c.service.run(P, {"action": "quote", "id": state["id"], "version": state["version"],
                                         "fields": FIELDS}, rid())
        assert quoted["manual_id"] == state["manual_id"] and quoted["providers"]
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


def test_one_order_read_for_an_uncontended_round_and_all_progress_events(store, monkeypatch):
    class Streaming(Quoter):
        async def fetch(self, caller, inputs, request_id, *, progress=None):
            full = await super().fetch(caller, inputs, request_id)
            for provider in reversed(full["providers"]):
                await progress({**full, "providers": [provider]})
            return full

    async def run():
        service = Workflow(store, Streaming(), {}, authorized, None)
        draft = await service.run(P, {"action": "start", "fields": FIELDS}, rid())
        reads = []
        read = store.read

        def counted(caller, key):
            reads.append(key)
            return read(caller, key)

        monkeypatch.setattr(store, "read", counted)
        result = await service.run(P, {"action": "quote", "id": draft["id"], "version": draft["version"],
                                       "fields": FIELDS}, rid())
        assert result["phase"] == "quoted" and len(result["providers"]) == 3
        assert reads == [draft["id"]]
        with store.cursor() as cur:
            cur.execute("SELECT revision,action FROM waybill_order_events WHERE order_id=%s ORDER BY revision",
                        (draft["id"],))
            events = [(row["revision"], row["action"]) for row in cur.fetchall()]
        assert events == list(enumerate(["create", "quote", "price_best", "price_yunda", "price_ronghui", "quoted"], 1))
        assert result["version"] == events[-1][0]

    asyncio.run(run())


@pytest.mark.parametrize("replace_inputs", [False, True])
def test_choose_as_prices_arrive_and_ignore_superseded_round(store, replace_inputs):
    async def run():
        class Staged(Quoter):
            async def fetch(self, caller, inputs, request_id, *, progress=None):
                full = await super().fetch(caller, inputs, request_id)
                full["providers"][0] = project({"ronghui": {"status": "success", "quotes": [
                    {"label": "融惠达", "product_name": "融惠达", "delivery_method": "派送",
                     "site_name": "样本站", "amount": "0"}]}})[0]
                for n, index in enumerate([1, 0, 2]):
                    await progress({**full, "providers": [full["providers"][index]]})
                    arrived[n].set()
                    await resume[n].wait()
                return full

        arrived, resume = ([asyncio.Event() for _ in range(3)] for _ in range(2))
        service = Workflow(store, Staged(), {}, authorized, None)
        draft = await service.run(P, {"action": "start", "fields": FIELDS}, rid())

        async def action(op, prior=None, **params):
            if prior:
                params.update(version=prior["version"])
            return await service.run(P, {"action": op, "id": draft["id"], **params}, rid())

        pending = asyncio.create_task(action("quote", draft, fields=FIELDS))
        await asyncio.wait_for(arrived[0].wait(), 3)
        early = await action("status")
        assert early["editable"] and early["phase"] == "quoting" and len(early["providers"]) == 1
        offer = early["providers"][0]["offers"][0]["id"]
        resume[0].set()
        await asyncio.wait_for(arrived[1].wait(), 3)
        chosen = await action("select", early, offer=offer)
        assert chosen["selected"] == offer and not chosen["can_confirm"]
        assert (await action("status"))["selected"] == offer
        with pytest.raises(OrderError):
            await action("select", early, offer=offer)
        other = chosen["providers"][0]["offers"][0]["id"]
        changed = await action("select", chosen, offer=other)
        edits = dict(FIELDS, remark="保留操作员输入")
        if replace_inputs:
            edits["weight_kg"] = "15"
        saved = await action("save", changed, fields=edits)
        resume[1].set()
        resume[2].set()
        finished = await pending
        assert finished["fields"] == edits
        if replace_inputs:
            assert finished == saved and not finished.get("providers") and not finished["selected"]
        else:
            assert finished["selected"] == other and finished["phase"] == "selected"
            assert len(finished["providers"]) == 3 and finished["providers"][2]["error"]
            assert finished["providers"][0]["offers"][0]["amount"] == "0"
            assert service.quotes.calls == 1
    asyncio.run(run())


def test_save_and_submit_share_one_manual_binding_even_from_two_tabs(store):
    async def run():
        c = await prepare(store)
        save = {k: c.confirm[k] for k in ("id", "version", "manual")}
        save["action"] = "save_boyi"
        results = await asyncio.gather(*[c.service.run(P, args, rid()) for args in [save, c.confirm]],
                                       return_exceptions=True)
        assert len([v for v in results if isinstance(v, OrderError)]) == 1
        row = store.read(P, save["id"])
        assert row["manual_number"] and row["manual_id"]
        assert c.carrier.count == int(row["phase"] == "issued")
        with store.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM boyi_waybills")
            assert cur.fetchone()["n"] == 1
        with pytest.raises(OrderError):
            await c.service.run(P, {**save, "version": row["version"]}, rid())
    asyncio.run(run())


def test_ambiguous_rejection_and_reserved_number_remain_lookup_only(store):
    async def run():
        c = await prepare(store)

        async def pending(request, estimate):
            raise NotIssued(account=request.account, attempt=request.attempt, reference="pending", no_reservation=False)
        c.carrier.submit = pending
        result = await c.service.run(P, c.confirm, rid())
        assert result["phase"] == "unknown" and result["manual_id"]
        with pytest.raises(OrderError):
            await c.service.run(P, {**c.confirm, "version": result["version"]}, rid())
    asyncio.run(run())


@pytest.mark.parametrize("key,product,number", [("ronghui", "融惠达", "R90000000001"),
                                               ("yunda", "一口价", "8000000001"),
                                               ("best", "示例产品", "82000000001")])
def test_only_selected_carrier_uses_actual_quantity_and_service_then_independent_read(store, key, product, number):
    async def run():
        class Three(Quoter):
            async def fetch(self, caller, inputs, request_id, *, progress=None):
                out = await super().fetch(caller, inputs, request_id)
                data = {name: {"status": "success", "quotes": [{
                    "label": "韵达派送（一口价）" if name == "yunda" else prod, "product_name": prod,
                    "delivery_method": "派送", "site_name": "平台网点", "amount": "9.00"}],
                    "delivery_notices": {"派送": {"scope": "ticket", "site": "平台网点", "lines": [],
                                                  "selected": "1.1.DISP" if name == "best" else ""}}}
                        for name, prod in (("yunda", "一口价"), ("ronghui", "融惠达"), ("best", "示例产品"))}
                return {**out, "accounts": {k: "fixture-" + k for k in data}, "providers": project(data)}

        events = []

        class Selected:
            async def final_price(self, req):
                assert req.platform == key and req.account == "fixture-" + key
                assert req.offer["product"] == product and req.offer["delivery"] == "派送"
                assert req.fields["quantity_lines"] == "100" and req.fields["package_type_lines"] == "箱"
                assert req.fields["volume_m3"] == "4" and req.fields["weight_kg"] == "1000"
                assert req.offer["service"] == ("1.1.DISP" if key == "best" else "")
                assert "freight_fee" not in req.fields and not req.boyi_number
                events.append("price")
                return Estimate(req.account, req.fingerprint, "12.50", ("原站提示",), "平台网点",
                                "price-read", ("示例平台明细",), "1000")

            async def submit(self, req, estimate):
                assert req.boyi_number and req.boyi_number == store.read(P, draft["id"])["manual_number"]
                assert estimate.amount == "12.50"
                events.append("submit")
                return number

            async def lookup(self, req, reported):
                assert reported == number and req.boyi_number
                events.append("lookup")
                return Readback(key, req.account, number, req.fingerprint, "issued-read", "12.50", req.attempt)

        quoter = Three()
        desk = Workflow(store, quoter, {key: Selected()}, authorized, None)
        fields = dict(FIELDS, quantity_lines="100", weight_kg="1000", volume_m3="4")
        draft = await desk.run(P, {"action": "start", "fields": fields}, rid())

        async def act(previous, op, **kw):
            return await desk.run(P, {"id": draft["id"], "version": previous["version"], "action": op, **kw}, rid())

        quoted = await act(draft, "quote", fields=fields)
        offer = next(p for p in quoted["providers"] if p["platform"] == key)["offers"][0]["id"]
        selected = await act(quoted, "select", offer=offer)
        priced = await act(selected, "estimate", offer=offer)
        assert priced["final"]["amount"] == "12.50" and priced["final"]["chargeable_weight"] == "1000"
        assert not priced["manual_id"] and events == ["price"]
        result = await act(priced, "confirm", offer=offer, manual=manual_form(
            quantity_lines="100", weight_volume="1000kg / 4m³"))
        assert result["phase"] == "issued" and result["receipt"]["number"] == number
        assert quoter.calls == 1 and events == ["price", "price", "submit", "lookup"]
    asyncio.run(run())


@pytest.mark.parametrize("site", ["测试站", "其他站"])
def test_read_only_recheck_cannot_become_an_issuance_or_survive_a_quantity_edit(store, site):
    async def run():
        class ReadOnly(Quoter):
            async def fetch(self, caller, inputs, request_id, *, progress=None, original=None):
                if original is None:
                    result = await super().fetch(caller, inputs, request_id)
                    return {**result, "can_recheck_yunda": True}
                assert original["accounts"] == {"yunda": "acct"}
                assert inputs == {"address": FIELDS["receiver_address"], "weight": 10.0, "volume": 0.1,
                                  "yunda_pieces": 100, "yunda_delivery": "派送"}
                return {"pieces": 100, "amount": "0", "site": site, "delivery": "派送", "chargeable_weight": "12",
                        "surcharges": [], "details": ["收派费 ¥0"], "invocation_id": request_id}

        w = Workflow(store, ReadOnly(), {}, authorized, None)
        fields = dict(FIELDS, quantity_lines="100")
        d = await w.run(P, {"action": "start", "fields": fields}, rid())

        async def act(view, action, **options):
            return await w.run(P, {"action": action, "id": d["id"], "version": view["version"], **options}, rid())

        q = await act(d, "quote", fields=fields)
        offer = q["providers"][1]["offers"][0]["id"]
        v = await act(q, "select", offer=offer)
        assert v["can_recheck"] and not v["can_confirm"]
        checked = await act(v, "estimate", offer=offer)
        assert not checked["can_confirm"] and not checked["manual_id"] and "final" not in checked
        if site == "其他站":
            assert checked["phase"] == "failed" and "recheck" not in checked
            return
        assert checked["recheck"]["amount"] == "0" and checked["recheck"]["pieces"] == 100
        with pytest.raises(OrderError):
            await act(checked, "confirm", offer=offer, manual=manual_form(quantity_lines="100"))
        updated = await act(checked, "save", fields=dict(fields, quantity_lines="101"))
        assert "recheck" not in updated and updated["selected"] == offer and w.quotes.calls == 1
        receipt = await act(updated, "save", fields=dict(fields, receipt_required=True))
        assert not receipt.get("can_recheck")
        with pytest.raises(OrderError):
            await act(receipt, "estimate", offer=offer)

    asyncio.run(run())
