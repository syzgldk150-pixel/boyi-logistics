"""Verified daily publication and live custody, using the isolated driver MySQL socket."""
import datetime as dt
import json
from functools import partial

import pytest

from agent import driver_worker
from agent.tms_runtime import driver_delivery as tms
from console.services.driver_delivery import admin, dashboard, history
from shared.driver_dispatch import DriverError, STATION, ZONE, current
from shared.driver_handover import settle_day
from tests.driver_publication_fixture import publish_driver_sheet
from tests.test_driver_dispatch import NO, PART, _call_evidence, _paper, _pool_dial, _pool_phones, client, db, transaction


def test_desk_18_pool_15_due_13_includes_history_and_two_exempt(db):
    day = dt.datetime.now(ZONE).date()
    first = str(day - dt.timedelta(days=7)) + " 23:59:59"
    codes = [f"R000004{i:05}" for i in range(18)]
    pickup, exempt = set(codes[-3:]), set(codes[1:3])
    sheet = {no: dict(signClass="pickup" if no in pickup else "exempt" if no in exempt else "due",
                      due=first if i < 3 else str(day) + " 23:59:59",
                      arrived=1 if i == 4 else 2) for i, no in enumerate(codes)}
    with transaction(db) as cur:
        cur.executemany("""INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,expected_quantity,
                        arrived_quantity,delivery_method) VALUES ('old',%s,%s,2,%s,'派送')""",
                        [(n, STATION, sheet[n]["arrived"]) for n in codes[:-1]])
        # One pickup lacks any arrival. The other two still look deliverable in the older arrival feed.
        publish_driver_sheet(cur, sheet)
        for no in (NO, PART):
            cur.execute("INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,%s)",
                        (no, json.dumps({"abnormal_sign": {"reason": "破损", "site": STATION, "at": first}})))
        desk = dashboard(cur)
        assert desk["signPublication"]["state"] == "ready"
        assert [r["no"] for r in desk["rows"] if r["published"]] == codes
        assert sum(r["claimable"] for r in desk["rows"]) == 15
        assert {r["no"] for r in desk["rows"] if r["outsideReview"]} == {NO, PART}
        assert sum(r["sheetColor"] == "red" for r in desk["rows"]) == 13
        assert all(len(r["sheetCells"]) == 12 for r in desk["rows"] if r["published"])
        assert all(not r["dispatchable"] for r in desk["rows"] if r["no"] in pickup)
    call = client(db, 1)
    pool = call("list")["rows"]
    assert [r["no"] for r in pool] == codes[:-3]
    assert pool[0]["due"] == first[:16] and pool[0]["signClass"] == "due"
    assert sum(r["signClass"] == "due" for r in pool) == 13
    assert {r["no"] for r in pool if r["signClass"] == "exempt"} == exempt
    for no in (NO, PART, *pickup):
        with pytest.raises(DriverError):
            call("claim", orders=[dict(no=no, version=1)])
        with pytest.raises(DriverError), transaction(db) as cur:
            admin(cur, "assign", dict(no=no, version=1, driver=2), "desk", True)
    result = call("claim", orders=[dict(no=codes[1], version=1)])
    assert sum(not r["owner"] for r in result["rows"]) == 14
    assert [r["signClass"] for r in result["rows"] if r["owner"]] == ["exempt"]


def test_future_arrivals_are_claimable_in_sheet_order_without_inflating_today(db):
    day = dt.datetime.now(ZONE).date()
    tomorrow = f"{day + dt.timedelta(days=1)} 23:59:59"
    codes = [f"R000005{i:05}" for i in reversed(range(33))]
    available = codes[:28]
    pickup, missing, signed, abnormal, legacy = codes[28:]
    exempt = set(available[1::3])
    sheet = {no: dict(signClass="exempt" if no in exempt else "future",
                      due=f"{day} 23:59:59" if no in exempt else tomorrow) for no in codes}
    sheet[pickup]["signClass"] = "pickup"
    sheet[legacy]["signClass"] = ""
    sheet[missing]["arrived"] = 0
    with transaction(db) as cur:
        cur.executemany("""INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,expected_quantity,
                         arrived_quantity,delivery_method) VALUES ('old',%s,%s,2,%s,'派送')""",
                        [(no, STATION, sheet[no].get("arrived", 2)) for no in codes])
        cur.executemany("INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,%s)", [
            (signed, json.dumps({"signed": True})), (abnormal, json.dumps({"abnormal_sign": {"reason": "破损"}}))])
        publish_driver_sheet(cur, sheet)
        desk = [r for r in dashboard(cur)["rows"] if r["published"]]
        assert [r["no"] for r in desk] == codes
        assert [r["no"] for r in desk if r["claimable"]] == available
        assert next(r for r in desk if r["no"] == missing)["reviewReason"] == "本站到货待核"
    first, old = client(db, 1), client(db, 2, supports_future=False)
    pool = first("list")["rows"]
    assert [r["no"] for r in pool] == available
    assert sum(r["signClass"] == "future" for r in pool) == 19
    assert sum(r["signClass"] == "exempt" for r in pool) == 9
    assert not any(r["signClass"] == "due" for r in pool)
    assert [r["no"] for r in old("list")["rows"]] == available[1::3]
    for no in (pickup, missing, signed, abnormal, legacy):
        with pytest.raises(DriverError):
            first("claim", orders=[dict(no=no, version=1)])
    with transaction(db) as cur:
        admin(cur, "assign", dict(no=available[0], version=1, driver=2), "desk", True)
    assert [r["no"] for r in old("list")["rows"] if r["owner"]] == [available[0]]
    assert [r["no"] for r in first("list")["rows"]] == available[1:]
    with pytest.raises(DriverError):
        first("claim", orders=[dict(no=available[0], version=1)])

    # A fully arrived future bill follows the same proof checks as a due delivery.
    complete_no = available[2]
    first("claim", orders=[dict(no=complete_no, version=1)])
    with transaction(db) as cur:
        cur.execute("UPDATE driver_settings SET automatic=1")
        cur.execute("""UPDATE driver_tasks SET details=JSON_OBJECT('receipt',false,'pay',0,'collect',0)
                       WHERE tracking_number=%s""", (complete_no,))
    proof = first("proof", id="9" * 32, no=complete_no, version=2, sign=_paper(complete_no), handover="本人入户")
    assert proof["state"] == "ready"


def test_future_partial_arrival_can_call_claim_print_and_release_but_not_sign(db):
    _pool_phones(db)
    day = dt.datetime.now(ZONE).date()
    future = dict(signClass="future", due=f"{day + dt.timedelta(days=2)} 23:59:59", arrived=1)
    with transaction(db) as cur:
        publish_driver_sheet(cur, {PART: future})
    call, other = client(db, 1), client(db, 2)
    assert call("contact", **_pool_dial(PART))["no"] == PART
    order = dict(no=PART, version=1)
    row, = call("claim", orders=[order])["rows"]
    assert row["owner"] and row["partialClaim"] and row["signClass"] == "future"
    assert not other("list")["rows"]
    with pytest.raises(DriverError):
        other("claim", orders=[order])
    claimed = dict(no=PART, version=2)
    row, = call("print", orders=[claimed], requestId="8" * 32)["rows"]
    assert row["print"] == "waiting"
    with pytest.raises(DriverError, match="未到齐"):
        call("proof", no=PART, version=2, id="3" * 32, sign=_paper(PART))
    call("release", orders=[dict(claimed, print="waiting")])
    row, = other("list")["rows"]
    assert row["no"] == PART and not row["owner"] and row["version"] == 3
    with transaction(db) as cur:
        assert history(cur, PART)["prints"][0]["state"] == "cancelled"


@pytest.mark.parametrize("kind", ["outside", "pickup", "syncing", "failed", "yesterday"])
@pytest.mark.parametrize("future", [False, True])
def test_old_pool_cannot_claim_dial_or_route_after_publication_change(db, kind, future):
    if future:
        with transaction(db) as cur:
            tomorrow = dt.datetime.now(ZONE).date() + dt.timedelta(days=1)
            publish_driver_sheet(cur, {NO: dict(signClass="future", due=f"{tomorrow} 23:59:59"), PART: "due"})
    call = client(db, 1)
    _pool_phones(db)
    assert len(call("list")["rows"]) == 2
    with transaction(db) as old:
        assert dashboard(old)["signPublication"]["state"] == "ready"
        with transaction(db) as cur:
            if kind in {"syncing", "failed"}:
                cur.execute("UPDATE daily_sign_sync_runs SET status=%s", ("running" if kind == "syncing" else "failed",))
            elif kind == "yesterday":
                publish_driver_sheet(cur, {NO: "exempt"}, dt.datetime.now(ZONE) - dt.timedelta(days=1))
            else:
                publish_driver_sheet(cur, {PART: "due"} if kind == "outside" else {NO: "pickup", PART: "due"})
        with pytest.raises(DriverError):
            current(old, NO, 1)
    reply = call("list")
    assert NO not in {r["no"] for r in reply["rows"]}
    if kind not in {"outside", "pickup"}:
        assert reply["signPublication"]["state"] != "ready" and reply["signPublication"]["message"]
    else:
        with transaction(db) as cur:
            row = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
            assert row["outsideReview"] == (kind == "outside") and not row["signed"]
    with pytest.raises(DriverError):
        call("claim", orders=[dict(no=NO, version=1)])
    with pytest.raises(DriverError):
        call("contact", **_pool_dial())
    with pytest.raises(DriverError):
        call("route", scope="pool", step="locate", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        assert not history(cur, NO)["dials"]


def test_abnormal_signature_never_counts_as_signed_or_returns_on_failed_refresh(db, monkeypatch):
    call = client(db, 1)
    stamp = "2026-01-03 10:12:00"
    scans = [dict(BILL_CODE=NO, SCAN_TYPE="异常签收", SCAN_DATE=stamp, SCAN_SITE=STATION, EXCEPTION_TYPE="破损"),
             dict(BILL_CODE=NO + "0001", SCAN_TYPE="签收"),
             dict(BILL_CODE=PART, SCAN_TYPE="到件")]
    monkeypatch.setattr(tms.tracking, "fetch_main_route_rows", lambda *args, **kwargs: scans)
    facts = tms.sign_statuses(None, [NO, PART])
    assert not facts[NO]["signed"] and not facts[PART].get("abnormal_sign")
    save = partial(driver_worker._save_signs, partial(transaction, db), [dict(tracking_number=NO, revision=1)])
    save(facts)
    save({})
    with transaction(db) as cur:
        row = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert row["abnormalSign"] == dict(reason="破损", site=STATION, at=stamp)
        assert row["outsideReview"] and not row["signed"] and not row["claimable"]
    assert [r["no"] for r in call("list")["rows"]] == [PART]
    with pytest.raises(DriverError, match="异常签收"):
        call("claim", orders=[dict(no=NO, version=1)])
    scans[0] = dict(BILL_CODE=NO, SCAN_TYPE="派件")
    save(tms.sign_statuses(None, [NO]))
    assert {r["no"] for r in call("list")["rows"]} == {NO, PART}


def test_removed_assignment_is_held_for_office_and_offline_proof_is_retained(db):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        publish_driver_sheet(cur, {PART: "due"})
        cur.execute("UPDATE driver_settings SET automatic=1")
    assert [r["no"] for r in call("list")["rows"]] == [PART]
    with pytest.raises(DriverError):
        call("print", orders=[dict(no=NO, version=2)], requestId="6" * 32)
    assert call("proof", no=NO, version=2, id="3" * 32, sign=_paper(NO))["state"] == "review"
    with transaction(db) as cur:
        row = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert row["outsideReview"] and row["driverId"] == 1 and row["hasProof"]
        assert "未列入" in row["reason"]


def test_history_keeps_assignments_and_print_attempts_across_versions(db):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    call("print", orders=[dict(no=NO, version=2)], requestId="7" * 32)
    call("release", orders=[dict(no=NO, version=2)])
    with transaction(db) as cur:
        admin(cur, "assign", dict(no=NO, version=3, driver=2), "desk", True)
        cur.executemany("INSERT INTO driver_events(actor,tracking_number,action) VALUES('system',%s,'location')",
                        [(NO,)] * 201)
        log = history(cur, NO)
        assert len(log["events"]) == 200
        assert [(e["action"], e["revision"]) for e in log["assignments"]] == [("assign", 4), ("release", 2), ("claim", 2)]
        assert log["assignments"][0]["driver"] == "示例乙"
        job, = log["prints"]
        assert not job["reprint"] and job["state"] == "cancelled" and job["driver"] == "示例甲"
        assert job["revision"] == 2 and job["at"] and job["updatedAt"]
        assert history(cur, PART)["prints"] == []


@pytest.mark.parametrize("running", [False, True])
def test_desk_rejects_mutations_after_claimed_bill_becomes_pickup(db, running):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        publish_driver_sheet(cur, {NO: "pickup", PART: "due"})
        if running:
            cur.execute("UPDATE daily_sign_sync_runs SET status='running' ORDER BY id DESC LIMIT 1")
    for op in ("assign", "location", "resolve", "handover", "match"):
        with pytest.raises(DriverError, match="自提运单仅可查看"), transaction(db) as cur:
            admin(cur, op, dict(no=NO, version=2), "desk", True)
    assert [row["no"] for row in call("list")["rows"]] == ([] if running else [PART])
    with transaction(db) as cur:
        assert history(cur, NO)["assignments"][0]["action"] == "claim"


def test_locked_sign_fact_blocks_older_consistent_read(db):
    with transaction(db) as old:
        assert dashboard(old)["signPublication"]["state"] == "ready"
        with transaction(db) as cur:
            cur.execute("""INSERT INTO driver_tasks(tracking_number,details) VALUES (%s,'{"signed":true}')
                           ON DUPLICATE KEY UPDATE details=VALUES(details)""", (NO,))
        with pytest.raises(DriverError, match="已签收"):
            current(old, NO, 1)


def test_no_arrival_is_display_only_and_not_counted_twice(db):
    with transaction(db) as cur:
        publish_driver_sheet(cur, {NO: "due", PART: "exempt", "R00000990001": "due"})
        row = next(r for r in dashboard(cur)["rows"] if r["no"] == "R00000990001")
        assert row["published"] and row["reviewReason"]
        assert not row["outsideReview"] and not row["claimable"]
    assert [r["no"] for r in client(db, 1)("list")["rows"]] == [NO, PART]


def test_known_withdrawal_stays_in_office_even_during_next_sync(db):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        cur.execute("UPDATE daily_sign_ledger SET r13_current=0 WHERE tracking_number=%s", (NO,))
        cur.execute("UPDATE daily_sign_sync_runs SET status='running' ORDER BY id DESC LIMIT 1")
    assert not call("list")["rows"]
    with pytest.raises(DriverError), transaction(db) as cur:
        admin(cur, "assign", dict(no=NO, version=2), "desk", True)
    with transaction(db) as cur:
        row = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert row["driverId"] == 1 and row["reviewReason"] and not row["canReturn"]


def test_confirmed_undelivered_returns_before_first_sync_but_cannot_be_reclaimed(db):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    call("contact", **_call_evidence("收货人要求延迟派送"))
    with transaction(db) as cur:
        cur.execute("UPDATE driver_tasks SET claimed_day=claimed_day-INTERVAL 1 DAY")
        cur.execute("UPDATE driver_problem_reports SET state='verified',guid='example-verified'")
        publish_driver_sheet(cur, {NO: "exempt"}, dt.datetime.now(ZONE) - dt.timedelta(days=1))
    settle_day(partial(transaction, db))
    other = client(db, 2)
    assert not other("list")["rows"]
    with pytest.raises(DriverError):
        other("claim", orders=[dict(no=NO, version=3)])
    with transaction(db) as cur:
        assert history(cur, NO)["assignments"][0]["action"] == "day_release"
        publish_driver_sheet(cur, {NO: "due"})
    assert other("list")["rows"][0]["signClass"] == "due"
