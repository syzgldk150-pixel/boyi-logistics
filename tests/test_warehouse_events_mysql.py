"""Real MySQL transaction, conflict, snapshot and post-midnight checks."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from jsonschema import validate

from shared.warehouse_contract import LOCAL, stamp
from shared.warehouse_store import observation_page, sync_status
from shared.warehouse_tools import OUTPUTS
from tests.mysql_isolated_fixtures import pytestmark, repository  # noqa: F401
from tests.test_warehouse_ingest import observation, send


def test_signed_batches_and_consistent_observations(repository):
    @contextmanager
    def connect():
        with repository.unit_of_work() as uow:
            yield uow.connection
            uow.commit()

    repo = SimpleNamespace(connect=connect)
    day = datetime.now(LOCAL).date() - timedelta(days=1)
    at = datetime.combine(day, datetime.min.time(), LOCAL) + timedelta(hours=22)
    first = observation(1, observed_at=stamp(at))
    second = observation(2, observed_at=stamp(at + timedelta(hours=2)), kind="relocate", zone_candidates=["隆回"])
    with connect() as conn:
        assert sync_status(conn)["last_contact"] is None
    assert send([], repo) == (200, {"ok": True, "data": {"accepted": 0}})
    assert send([first], repo)[0] == 200
    assert send([first], repo)[0] == 200
    assert send([dict(first, camera=7), second], repo)[0] == 409
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM warehouse_observations")
            assert cur.fetchone()["n"] == 1
            cur.execute("""INSERT INTO scan_codes(snapshot_date,raw_code,code_type,main_tracking,destination,scanned_at,last_seen_at)
                           VALUES (%s,'DEMO0001','main','DEMO0001','隆回',%s,%s)""",
                        (day, at.replace(tzinfo=None), at.replace(tzinfo=None)))
        result = observation_page(conn, day=day.isoformat(), codes=[], after=0, revision=0)
        validate(instance=result, schema=OUTPUTS["warehouse-events"])
        assert result["last_contact"]
        assert result["scans"][0]["destination"] == "隆回"
        assert result["events"][0]["link_type"] == "piece"
        assert result["events"][0]["track_id"] != first["track_id"]
    assert send([second], repo)[0] == 200
    with connect() as conn:
        previous = observation_page(conn, day=day.isoformat(), codes=[], after=0, revision=result["revision"])
        assert previous["events"] == result["events"]
        for date, codes in [(day.isoformat(), []), ("", ["DEMO0001"])]:
            latest = observation_page(conn, day=date, codes=codes, after=0, revision=0)
            assert [row["kind"] for row in latest["events"]] == ["drop", "relocate"]
        assert observation_page(conn, day="", codes=["DEMO0002"], after=0, revision=0)["events"] == []
        with pytest.raises(ValueError):
            observation_page(conn, day="", codes=[], after=0, revision=0)


def test_paged_read_excludes_later_evidence_until_a_fresh_query(repository):
    from shared.warehouse_store import PAGE_SIZE, accept_events

    day = datetime.now(LOCAL).date() - timedelta(days=3)
    at = datetime.combine(day, datetime.min.time(), LOCAL) + timedelta(hours=10)
    events = [
        observation(i, event_id=f"paging:{i}", observed_at=stamp(at + timedelta(seconds=i)), association="candidate",
                    code=None, pallet_id=None, track_id=f"track:{i}")
        for i in range(PAGE_SIZE + 2)
    ]
    with repository.unit_of_work() as uow:
        for index in range(0, len(events), 100):
            accept_events(uow.connection, events[index:index + 100])
        conn = uow.connection
        revision = sync_status(conn)["revision"]
        cutoff = stamp(at + timedelta(seconds=PAGE_SIZE))
        args = dict(day=day.isoformat(), codes=[], revision=revision, as_of=cutoff)
        first = observation_page(conn, after=0, **args)
        validate(instance=first, schema=OUTPUTS["warehouse-events"])
        assert len(first["events"]) == PAGE_SIZE and first["has_more"]
        last = observation_page(conn, after=first["next_cursor"], **args)
        assert not last["has_more"] and len(last["events"]) == 1
        assert last["as_of"] == cutoff and last["next_cursor"] == revision
        for invalid in ("", "2026-12-10", stamp(datetime.now(LOCAL) + timedelta(minutes=5))):
            with pytest.raises(ValueError):
                observation_page(conn, after=first["next_cursor"], **{**args, "as_of": invalid})
        fresh = observation_page(conn, after=0, day=day.isoformat(), codes=[], revision=0)
        current = observation_page(conn, day=day.isoformat(), codes=[], revision=fresh["revision"],
                                   as_of=fresh["as_of"], after=fresh["next_cursor"])
        assert len(current["events"]) == 2
        assert current["events"][0] == last["events"][0]


def test_second_writer_cannot_allocate_ids_below_a_readers_committed_cursor(repository):
    from unittest.mock import patch

    import pymysql

    from shared.warehouse_store import accept_events

    with repository.unit_of_work() as pending, repository.unit_of_work() as waiting:
        first, second = pending.connection, waiting.connection
        assert first.thread_id() != second.thread_id()
        initial = sync_status(second)["revision"]
        accept_events(first, [observation(event_id="concurrent:first")])
        # The receiving service must serialize batches BEFORE allocating seq.
        # An uncommitted earlier batch must not be overtaken by another writer.
        cursor = second.cursor()
        cursor.execute("SET SESSION innodb_lock_wait_timeout=1")
        with patch.object(cursor, "executemany", wraps=cursor.executemany) as insert:
            with pytest.raises(pymysql.err.OperationalError) as caught:
                accept_events(SimpleNamespace(cursor=lambda: cursor), [observation(event_id="concurrent:second")])
            assert caught.value.args[0] == 1205
            insert.assert_not_called()
        waiting.rollback()
        pending.rollback()
    with repository.unit_of_work() as fresh:
        assert sync_status(fresh.connection)["revision"] == initial
