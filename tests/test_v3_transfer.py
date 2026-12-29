"""Single-host handover drill. Real Unix control and MySQL sessions, simulated systemd and routing."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import Mock
from uuid import uuid4

import pymysql
import pytest

from database_composition import AgentLease, _LOCK
from deploy.slots import coordinator
from deploy.slots.coordinator import Coordinator, atomic_json, manifest, read_json
from deploy.slots.host import Host
from release_channels import _stored_blockers
from scripts.run_migrations import MIGRATIONS_DIR, split_sql_statements
from shared.release_slot import ReleaseBlocked, SlotControl, SlotIdentity, slot_request

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1" or os.getenv("V3_ISOLATED_MYSQL") != "1",
    reason="requires explicit V3 opt-in and isolated MySQL",
)


@pytest.fixture()
def isolated_connection():
    if (os.getenv("AGENT_DB_HOST"), os.getenv("AGENT_DB_PORT")) != ("127.0.0.1", "33330"):
        pytest.fail("slot transfer drills require the disposable loopback MySQL on port 33330")
    options = dict(host="127.0.0.1", port=33330, user=os.environ["AGENT_DB_USER"],
                   password=os.getenv("AGENT_DB_PASS", ""), autocommit=True,
                   cursorclass=pymysql.cursors.DictCursor, connect_timeout=3, read_timeout=3, write_timeout=3)
    # The actual Agent lock derives its name from DATABASE(). Each run gets
    # a new empty database and cannot interfere with any other test's lease.
    name = "test_v3_slots_" + uuid4().hex
    with pymysql.connect(**options) as admin, admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE {name}")
        try:
            conn = partial(pymysql.connect, database=name, **options)
            with conn() as db, db.cursor() as cursor:
                for file in ("086_agent_review_requests.sql", "123_ai_service.sql", "126_driver_dispatch.sql"):
                    for statement in split_sql_statements((MIGRATIONS_DIR / file).read_text(encoding="utf-8")):
                        cursor.execute(statement)
            yield conn
        finally:
            cur.execute(f"DROP DATABASE {name}")


class DrillHost:
    check_observation = staticmethod(Host.check_observation)

    def __init__(self, root, connect):
        self.root, self.connect = root, connect
        self.controls = {}
        self.leases = {}
        self.activations = []
        self.waiter = self.failure = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.route_targets = {
            service: SlotIdentity(service, "A", "a" * 40, "active", root, 1)
            for service in ("agent", "console")
        }

    def setup(self):
        for target in self.route_targets.values():
            self.start(target)
        atomic_json(self.root / "current.json", manifest(self.route_targets))

    def close(self):
        for control in list(self.controls.values()):
            self.stop(control.identity)
        self.pool.shutdown(wait=True)

    def assert_owner(self, target):
        lease = self.leases[target.address]
        lease.check()
        with self.connect() as observer, observer.cursor() as cur:
            cur.execute(f"SELECT IS_USED_LOCK({_LOCK}) AS owner, GET_LOCK({_LOCK},0) AS rival")
            assert cur.fetchone() == {"owner": lease.connection.thread_id(), "rival": 0}
        assert sum(lease.connection is not None and lease.connection.open
                   for lease in self.leases.values()) == 1

    def check_resources(self, *, start, scope=None):
        if start:
            assert scope == "agent"

    def check_pid(self, target, pid):
        assert pid == os.getpid() and target.address in self.controls

    def independent_snapshot(self, slots, incoming=None):
        self.assert_owner(slots["agent"])
        return "1" * 64

    def verify_recovery(self, before, after):
        assert before["agent"].sha != after["agent"].sha
        assert before["console"] == after["console"]

    def prepare(self, before, after, services):
        assert services == ("agent",)
        assert before["agent"].slot != after["agent"].slot

    def is_inactive(self, target):
        return target.address not in self.controls

    def assert_inactive(self, target):
        assert target.address not in self.controls and not target.address.exists()

    def start(self, target):
        started = wechat_ready = target.role == "active"
        if target.service == "agent":
            lease = self.leases[target.address] = AgentLease(self.connect)
            if started:
                lease.acquire()
            else:
                lease.suspended = True

        def evidence():
            if target.service != "agent":
                return {}
            return {**lease.evidence(self.connect), "business_started": started, "wechat_ready": wechat_ready,
                    "channel_modes": getattr(self, "new_modes", 0) if target.role == "candidate" else 0}

        def transition(action):
            nonlocal started, wechat_ready
            if target.service != "agent":
                assert action in ("freeze", "thaw")
                return
            if action in ("promote", "reacquire"):
                lease.acquire()
                wechat_ready = action == "promote"
            elif action == "release":
                lease.release()
                started = False
            elif action == "activate":
                lease.check()
                if self.failure == "activation_refused":
                    raise RuntimeError("late gate")
                started = True
                if self.failure == "activation_ambiguous":
                    raise RuntimeError("lost process supervision")
                self.activations.append(target.epoch)
            elif action in ("freeze", "thaw"):
                lease.check()
                started = True
                wechat_ready = action == "thaw"
            else:
                raise AssertionError(action)

        control = self.controls[target.address] = SlotControl(
            target, blockers=lambda: _stored_blockers(self.connect) if target.service == "agent" else {},
            transition=transition, evidence=evidence,
        )
        control.start()

    def stop(self, target):
        self.controls.pop(target.address).close()
        if target.service == "agent":
            self.leases.pop(target.address).close()

    def preflight(self, scope):
        assert scope == "agent"
        self.assert_owner(self.route_targets["agent"])
        assert sum(control.accepting for control in self.controls.values()) == 2

    def last_guard(self):
        old = self.route_targets
        assert not any(control.accepting for control in self.controls.values())
        self.assert_owner(old["agent"])
        console = self.controls[old["console"].address]

        def request():
            if not console.enter(timeout=5):
                return False
            console.leave()
            return True

        self.waiter = self.pool.submit(request)
        deadline = time.monotonic() + 2
        while not slot_request(old["console"])["waiting"]:
            assert time.monotonic() < deadline
            time.sleep(0.001)
        if self.failure == "late_work":
            raise ReleaseBlocked("late_work")

    def signed_health(self, target):
        assert not any(control.accepting for control in self.controls.values())
        self.assert_owner(target)
        if self.failure == "prepared_failure":
            raise ReleaseBlocked("prepared_failure")

    def route(self, slots):
        self.assert_owner(slots["agent"])
        assert self.controls[slots["agent"].address].accepting
        assert not self.controls[self.route_targets["agent"].address].accepting
        self.route_targets = slots

    def drain_connections(self):
        self.assert_owner(self.route_targets["agent"])

    def verify_route(self, slots):
        assert manifest(slots) == manifest(self.route_targets)

    def verify_live(self, slots):
        assert self.waiter.result(timeout=2)
        for target in slots.values():
            assert slot_request(target)["accepting"]
        self.assert_owner(slots["agent"])


@pytest.fixture()
def drill(isolated_connection):
    # Keep AF_UNIX paths below the Linux limit even under long pytest basetemps.
    scratch = Path(__file__).resolve().parents[1] / ".task_tmp" / "v3"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="transfer-") as temp:
        host = DrillHost(Path(temp), isolated_connection)
        try:
            host.setup()
            yield Coordinator(host.root, host), host
        finally:
            host.close()


def test_100_isolated_agent_handovers(drill):
    manager, host = drill
    durations = []
    for epoch in range(2, 102):
        result = manager.run(f"{epoch:040x}", "agent")
        assert result["phase"] == "complete" and result["epoch"] == epoch
        assert len(host.leases) == 1 and len(host.controls) == 2
        assert host.activations == list(range(2, epoch + 1))
        durations.append(result["handover_ms"])
    durations.sort()
    print(f"100 isolated Agent transfers in ms: p50={durations[49]} p95={durations[94]} max={durations[-1]}")
    assert durations[94] <= 5000


@pytest.mark.parametrize("phase", ["late_work", "prepared_failure"])
def test_pre_activation_abort_restores_only_old_owner(drill, phase):
    manager, host = drill
    old = manager.current()
    host.failure = phase
    with pytest.raises(ReleaseBlocked, match=phase):
        manager.run("b" * 40, "agent")
    assert read_json(manager.journal)["phase"] == "aborted"
    assert not host.activations
    assert manifest(manager.current()) == manifest(old)
    host.verify_live(old)


def test_missing_activation_ack_never_repeats_work_or_revives_incumbent(drill, monkeypatch):
    manager, host = drill
    original_request = coordinator.slot_request
    candidate = None

    def drop_ack(target, action="status", **kwargs):
        nonlocal candidate
        reply = original_request(target, action, **kwargs)
        if action == "activate":
            candidate = target
            raise ReleaseBlocked("ack_lost")
        return reply

    monkeypatch.setattr(coordinator, "slot_request", drop_ack)
    with pytest.raises(ReleaseBlocked, match="ack_lost"):
        manager.run("b" * 40, "agent")
    assert host.activations == [2]
    host.assert_owner(candidate)
    assert slot_request(candidate)["state"] == "active"
    assert slot_request(host.route_targets["agent"])["state"] == "released"
    with pytest.raises(ReleaseBlocked):
        manager.run("c" * 40, "agent")
    assert host.activations == [2]
    # Recovery has to inspect actual ownership after a lost reply, then finish
    # the route without submitting another potentially side-effecting action.
    verify = Mock(wraps=host.verify_recovery)
    monkeypatch.setattr(host, "verify_recovery", verify)
    verify.side_effect = ReleaseBlocked("runtime_unverified")
    with pytest.raises(ReleaseBlocked, match="runtime_unverified"):
        manager.resolve()
    assert host.activations == [2] and manager.current()["agent"].sha == "a" * 40
    verify.side_effect = None
    recovered = manager.resolve()
    assert recovered["phase"] == "complete" and recovered["independent_ok"] is True
    assert verify.call_count == 2
    assert recovered["handover_ms"] > 0
    assert read_json(manager.journal)["handover_ms"] == recovered["handover_ms"]
    assert manager.current()["agent"].target() == candidate.target()
    assert host.activations == [2] and len(host.leases) == 1
    host.verify_live(manager.current())


def test_real_business_rows_prevent_release_before_any_side_effect(drill):
    manager, host = drill
    with host.connect() as conn, conn.cursor() as cursor:
        cursor.execute("""INSERT INTO driver_print_jobs(request_id,tracking_number,driver_id,revision,reprint,state)
                          VALUES('req','offline',1,1,0,'sending'), ('waiting','queued',1,1,0,'waiting')""")
        cursor.execute("""INSERT INTO voice_sms VALUES('sms','call',UTC_TIMESTAMP(),'PENDING',
                          'offline','test',UTC_TIMESTAMP())""")
        cursor.execute("""INSERT INTO voice_calls(id,direction,phone,state,started,transcript)
                          VALUES('call','TRIAL','','ACTIVE',UTC_TIMESTAMP(),JSON_ARRAY())""")
        cursor.execute("""INSERT INTO voice_followups (call_id,reason,state,created)
                          VALUES('call','offline','WAITING',UTC_TIMESTAMP())""")
    assert slot_request(host.route_targets["agent"])["blockers"] == {
        "driver_print": 1, "voice_calls": 1, "voice_sms": 1, "voice_takeover": 1,
    }
    with pytest.raises(ReleaseBlocked, match="business_busy"):
        manager.run("b" * 40, "agent")
    assert not manager.journal.exists() and not host.activations
    assert all(control.accepting for control in host.controls.values())
    host.assert_owner(host.route_targets["agent"])

@pytest.mark.parametrize("started", [False, True])
def test_interrupted_activation_requires_confirmed_absence_of_effects(drill, started):
    manager, host = drill
    before = manager.current()
    host.failure = "activation_ambiguous" if started else "activation_refused"
    with pytest.raises(ReleaseBlocked):
        manager.run("f" * 40, "agent")
    assert read_json(manager.journal)["phase"] == "activating"
    if started:
        with pytest.raises(ReleaseBlocked, match="activation_unconfirmed"):
            manager.resolve()
        assert slot_request(before["agent"])["state"] == "released"
        assert not host.activations
    else:
        assert manager.resolve()["phase"] == "aborted"
        host.verify_live(before)
        assert len(host.leases) == 1 and not host.activations


def test_channel_change_aborts_before_freeze_or_lease_release(drill):
    manager, host = drill
    before = manager.current()
    host.new_modes = 1
    with pytest.raises(ReleaseBlocked, match="channel_modes_mismatch"):
        manager.run("b" * 40, "agent")
    assert not host.activations
    assert read_json(manager.journal)["phase"] == "aborted"
    assert manifest(manager.current()) == manifest(before)
    assert host.waiter is None  # No request had to wait for a transfer.
    for target in before.values():
        assert slot_request(target)["accepting"]
    host.assert_owner(before["agent"])


@pytest.mark.parametrize("fault", ["pre", "post", "changed"])
def test_independent_checks_do_not_repeat_a_completed_activation(drill, monkeypatch, fault):
    manager, host = drill
    old = manager.current()
    error = ReleaseBlocked("independent_service_unverified")
    proof = Mock(side_effect=[error] if fault == "pre" else ["1" * 64, error if fault == "post" else "2" * 64])
    monkeypatch.setattr(host, "independent_snapshot", proof)
    if fault == "pre":
        with pytest.raises(ReleaseBlocked, match="independent_service_unverified"):
            manager.run("b" * 40, "agent")
        assert not manager.journal.exists() and manager.current() == old
        assert host.activations == [] and len(host.controls) == 2
    else:
        result = manager.run("b" * 40, "agent")
        assert result["phase"] == "complete" and result["independent_ok"] is False
        assert manager.resolve() == result and proof.call_count == 2
        assert manager.current()["agent"].sha == "b" * 40 and host.activations == [2]
    host.assert_owner(manager.current()["agent"])


def test_single_agent_rollback_uses_new_epoch_without_switching_console(drill):
    manager, host = drill
    before = manager.current()
    assert manager.run("b" * 40, "agent")["independent_ok"] is True
    result = manager.run(None, "agent", rollback=True)
    assert result["phase"] == "complete" and result["independent_ok"] is True
    restored = manager.current()
    assert restored["console"] == before["console"]
    assert restored["agent"].sha == before["agent"].sha and restored["agent"].epoch == 3
    assert host.activations == [2, 3]
    host.assert_owner(restored["agent"])
