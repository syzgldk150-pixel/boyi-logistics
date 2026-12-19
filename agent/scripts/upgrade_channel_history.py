"""One-time, online v1 inbox upgrade. Run with the attested incumbent's libraries."""
from __future__ import annotations

import argparse
from contextlib import closing
import fcntl
import os
from pathlib import Path
import time

from agent.channel_history import FailureTracker, history_schema, installed, receipts_idle
from agent.runtime_config import load_agent_environment
from agent.wechat_bot import gateway as wechat
from deploy.slots.coordinator import Coordinator
from deploy.slots.host import HOME, ROOT, RELEASES, Host, run, verify_tree
from feishu import bot
from feishu.gateway_inbox import Inbox
from shared.release_slot import ReleaseBlocked


def install(db, *, adopt_legacy=False):
    """Explicit upgrade of local gateway metadata, never part of slot prewarm."""
    if installed(db):
        return
    for statement in history_schema().values():
        db.execute(statement)
    # On a restart we cannot infer what happened to the old process's fragments.
    # Only the live upgrade can attest the incumbent and adopt the observed bit.
    db.execute("""INSERT INTO channel_incidents(legacy,marks,source_born,source_owner)
                  SELECT 1,1,CASE WHEN ? THEN born END,CASE WHEN ? THEN owner END
                  FROM channel WHERE failed=1""", (adopt_legacy, adopt_legacy))


def _check_active(manager, slots, pending=None):
    if manager.current() != slots:
        raise ReleaseBlocked("slot_changed")
    for name, target in slots.items():
        manager._inspect(target, "active", idle=name == "console")
        if manager.status[target.address]["waiting"]:
            raise ReleaseBlocked("requests_pending")
    status = manager.status[slots["agent"].address]
    if status["evidence"].get("channel_modes") != 3:
        raise ReleaseBlocked("independent_gateways_required")
    counts = status["blockers"]
    actual = {name for name in ("feishu", "wechat") if counts.get(name + "_inbox_unverified") == 1}
    if (counts != {name + "_inbox_unverified": 1 for name in actual}
            or pending is not None and pending != actual):
        raise ReleaseBlocked("business_or_channel_changed")
    return actual


def _verify(inbox, cursor, pid, failed):
    name = inbox.channel
    current = int(run("systemctl", "show", f"boyi-{name}-gateway.service", "-p", "MainPID", "--value"))
    if pid <= 0 or current != pid:
        raise ReleaseBlocked("receiver_changed")
    state = inbox.observe_owner(cursor, bot._LEASE_NAME if name == "feishu" else wechat.LEASE_NAME)
    if state.waiting or state.unfinished != int(failed):
        raise ReleaseBlocked("delivery_unfinished")
    with inbox._db() as db:
        _require_idle(db, inbox, pid, state.owner, failed)
    return state.owner


def _require_idle(db, inbox, pid, owner, failed):
    installed(db)  # Reject a partial or divergent upgrade before touching either inbox.
    row = db.execute("SELECT pid,owner,failed,busy FROM channel WHERE protocol=1 AND app=?",
                     (inbox._identity,)).fetchall()
    if row != [(pid, owner, int(failed), 0)] or db.execute(
            "SELECT 1 FROM deliveries WHERE phase IN ('waiting','claimed','unknown') LIMIT 1").fetchone():
        raise ReleaseBlocked("inbox_changed")
    if inbox.channel == "wechat" and not receipts_idle(inbox.directory, db):
        raise ReleaseBlocked("wechat_receipts_pending")


def upgrade(manager, slots, pids, inboxes, cursor, *, apply):
    pending = _check_active(manager, slots)
    owners = {name: _verify(inbox, cursor, pids[name], name in pending)
              for name, inbox in inboxes.items()}
    print("channel_history=verified pending=" + (",".join(sorted(pending)) or "none"), flush=True)
    if not apply:
        return
    trackers = {}
    for name, inbox in inboxes.items():
        with inbox._db(write=True) as db:
            _require_idle(db, inbox, pids[name], owners[name], name in pending)
            install(db, adopt_legacy=True)
        trackers[name] = FailureTracker(inbox)
    # No locks on channel data between observations. New claims, busy periods
    # and repeat failures invalidate the observed interval, also on v1 writers.
    for attempt in range(7):
        if attempt:
            time.sleep(1.05)
        _check_active(manager, slots, pending)
        for name, inbox in inboxes.items():
            if _verify(inbox, cursor, pids[name], name in pending) != owners[name]:
                raise ReleaseBlocked("receiver_changed")
        if not pending:
            print("channel_history=complete")
            return
        for name in sorted(pending):
            if trackers[name].observe(owners[name]):
                pending.remove(name)
                print(f"channel_history=archived channel={name}", flush=True)
    raise ReleaseBlocked("receiver_not_stable")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-sha", required=True)
    parser.add_argument("--feishu-pid", required=True, type=int)
    parser.add_argument("--wechat-pid", required=True, type=int)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if os.geteuid() == 0 or Path.home() != HOME:
        raise ReleaseBlocked("unexpected_account")
    with (ROOT.parent / "release.lock").open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host = Host(None, None, None)
        manager = Coordinator(ROOT, host)
        slots = manager.check("console")  # Inspect the Agent blockers individually below.
        agent = slots["agent"]
        if agent.sha != args.agent_sha or Path.cwd() != RELEASES / agent.sha:
            raise ReleaseBlocked("unexpected_release")
        for target in slots.values():
            verify_tree(target)
        host.verify_live(slots)
        os.environ["BOYI_RELEASE_SLOT"] = agent.slot
        load_agent_environment()
        inboxes = {"feishu": Inbox.configured(), "wechat": wechat.configured()}
        pids = {"feishu": args.feishu_pid, "wechat": args.wechat_pid}
        with closing(wechat._connect()) as conn, conn.cursor() as cursor:
            upgrade(manager, slots, pids, inboxes, cursor, apply=args.apply)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        code = str(exc) if isinstance(exc, ReleaseBlocked) else type(exc).__name__
        raise SystemExit("channel_history=blocked reason=" + code) from None
