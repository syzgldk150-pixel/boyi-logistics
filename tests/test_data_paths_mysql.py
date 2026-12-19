"""Driver session reuse and Direct history projection on a disposable migrated MySQL 8."""
from contextlib import closing
from datetime import datetime, timedelta
from functools import partial
import json
import os
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.driver_worker import reserve, transaction
from database_composition import ReleasePool
from shared.plugin_invocation_repository import PluginInvocationRepository
from tests.mysql_isolated_fixtures import migrated_database, pytestmark  # noqa: F401


@pytest.fixture(scope="module", autouse=True)
def require_isolated_server():
    if os.environ.get("AGENT_DB_HOST") != "127.0.0.1" or os.environ.get("AGENT_DB_PORT") != "33330":
        pytest.fail("data path integration requires isolated MySQL on 127.0.0.1:33330")


def test_driver_pool_tracks_slot_and_rolls_back_between_claims(migrated_database):
    fixture, name = migrated_database
    factory = fixture._repository(name)._connection_factory
    with closing(ReleasePool(factory, read_only=True)) as pool:
        db = partial(transaction, pool)

        def session(read_only):
            with db() as cur:
                cur.execute("SELECT CONNECTION_ID() AS sid, @@session.transaction_read_only AS ro, @@autocommit AS ac")
                row = cur.fetchone()
                assert row["ro"] == read_only and row["ac"] == 0
                return row["sid"]

        standby = session(True)
        pool.set_read_only(False)
        active = session(False)
        assert active != standby
        with pytest.raises(ValueError, match="synthetic"):
            with db() as cur:
                cur.execute("INSERT INTO driver_tasks(tracking_number) VALUES ('never-commit')")
                raise ValueError("synthetic interrupted transaction")
        with db() as cur:
            cur.execute("SELECT tracking_number FROM driver_tasks WHERE tracking_number='never-commit'")
            assert cur.fetchone() is None
            cur.execute("INSERT INTO driver_tasks(tracking_number,print_state) VALUES ('expired','sending')")
            cur.execute(
                "INSERT INTO driver_print_jobs(request_id,tracking_number,driver_id,revision,reprint,state,updated_at)"
                " VALUES (%s,'expired',1,1,0,'sending',NOW()-INTERVAL 6 MINUTE)", (uuid4().hex,),
            )
        for kind in ("print", "sign") * 3:
            assert reserve(db, kind) is None
            assert session(False) == active
        with db() as cur:
            cur.execute("SELECT j.state,t.print_state FROM driver_tasks t JOIN driver_print_jobs j"
                        " ON t.tracking_number=j.tracking_number WHERE t.tracking_number='expired'")
            assert cur.fetchone() == {"state": "unknown", "print_state": "unknown"}
        pool.set_read_only(True)
        assert session(True) != active


def test_history_database_projection_matches_detail_types_order_and_limits(migrated_database):
    fixture, name = migrated_database
    repo = PluginInvocationRepository(fixture._repository(name))
    service = DirectPluginInvocationService(repo, SimpleNamespace(), None)
    now = datetime(2026, 7, 1)
    values = [True, False, 1, "true", None, [], {"value": True}, True]
    rows = []
    ids = [str(UUID(int=i + 1)) for i in range(105)]
    for i, identity in enumerate(ids):
        args = {"dry_run": values[i]} if i < len(values) else {}
        args["private_field"] = "synthetic"
        status = ("STARTING", "CANCELLING", "RUNNING")[i] if i < 3 else "COMPLETED"
        started = now - timedelta(days=1) if i < 3 else now - timedelta(seconds=i)
        rows.append((identity, uuid4().hex * 2, uuid4().hex * 2, identity, "other" if i == 104 else "example",
                     str(uuid4()), status, json.dumps(args), json.dumps({"data": "x" * (65536 if i == 3 else 4)}),
                     ids[0] if i == 7 else None, started, None if i < 3 else started))
    with fixture._connection(name) as conn, conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO automation_plugin_invocations
                (invocation_id,request_key_sha256,request_sha256,request_id,automation_id,operation,source,
                 actor_id,owner_id,status,invocation_json,arguments_json,result_json,preview_invocation_id,
                 started_at,finished_at,updated_at)
               VALUES (%s,%s,%s,%s,%s,'run','scheduler','test',%s,%s,'{}',%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
            rows,
        )
        conn.commit()
    projected = repo.list_recent("example")
    assert len(projected) == 30
    assert all(not ({"invocation_json", "result_json", "actor_id"} & row.keys()) for row in projected)
    assert all(set(row["arguments_json"]) == {"dry_run"} for row in projected)
    history = service.list_recent("example")
    assert [r["invocation_id"] for r in history] == [*reversed(ids[:3]), *ids[3:30]]
    assert [r["invocation_phase"] for r in history[:9]] == [
        "run", "run", "preview", "run", "run", "run", "run", "formal", "run",
    ]
    for row in history[:9]:
        detail = service._public(repo.get(row["invocation_id"]))
        assert row == {k: v for k, v in detail.items() if k not in {"result", "output"}}
    assert len(repo.get(ids[3])["result_json"]["data"]) == 65536
    assert service.list_recent("example", limit=0) == history[:1]
    assert len(service.list_recent("example", limit=101)) == 100
    assert [r["invocation_id"] for r in service.list_recent("other")] == ids[-1:]


def test_arrival_ids_match_full_read_and_malformed_prior_items_block_writes(migrated_database, monkeypatch):
    from unittest.mock import Mock

    from agent.automation_plugins.errors import PluginExecutionError
    from plugin_core_adapters import arrival
    from tools import phase7_mysql_store

    fixture, name = migrated_database
    monkeypatch.setattr(phase7_mysql_store, "_connect", fixture._repository(name)._connection_factory)
    day = "2026-08-15"
    with fixture._connection(name) as connection, connection.cursor() as cursor:
        for ident in ("old", "empty"):
            cursor.execute(
                "INSERT INTO arrival_forecast_runs(run_id,business_date,status,fingerprint) VALUES (%s,%s,'success',%s)",
                (ident, day, "a" * 64),
            )
        cursor.execute(
            "INSERT INTO arrival_forecast_items(run_id,tracking_number,payload_json) VALUES "
            "('old','one',JSON_OBJECT('data','test')),('old','two',NULL)"
        )
        for ident, active in (("active", 1), ("retired", 0)):
            cursor.execute(
                "INSERT INTO arrival_stat_runs(run_id,business_date,status,is_active,fingerprint)"
                " VALUES (%s,%s,'success',%s,%s)", (ident, day, active, "b" * 64),
            )
        connection.commit()
        for kind, expected in (("forecast", {"old", "empty"}), ("arrival", {"active"})):
            assert arrival._snapshot_run_ids(kind, day) == {row["run_id"] for row in arrival._snapshot_runs(kind, day)}
            assert arrival._snapshot_run_ids(kind, day) == expected
            assert not arrival._snapshot_run_ids(kind, "2026-08-16")
        cursor.execute("UPDATE arrival_forecast_items SET payload_json=JSON_ARRAY(1) WHERE run_id='old'")
        connection.commit()
    write = Mock()
    monkeypatch.setattr(arrival, "_write_forecast", write)
    with pytest.raises(PluginExecutionError) as error:
        arrival._replace_arrival_forecast_snapshot([], day)
    assert error.value.code == "BROKER_PROJECTION_FAILED"
    write.assert_not_called()
