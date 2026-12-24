"""Exercise real delivery SQL only on the local disposable Unix socket, no TMS or printer."""

import asyncio
import base64
import datetime as dt
import io
import json
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pymysql
import pytest

from agent.driver_fees import estimates
from agent.driver_worker import run_once, transaction, suggestions
from agent.tms_runtime import driver_delivery as tms
from console.services.driver_delivery import admin, dashboard, mobile
from shared.driver_dispatch import DriverError, STATION, Unbound, ZONE, digest, proof_identity, rows as driver_rows
from shared.driver_handover import progress, settle_day
from shared.driver_maps import locate_pending, road_order
from shared.finance.delivery_bills import parse_rule_form

ROOT = Path(__file__).resolve().parents[1]
NO = "R00000006832"
PART = "R00000005076"


def test_price_matches_driver_rule():
    class Finance:
        def delivery_rules(self):
            result = []
            for i, price in enumerate(("8", "10")):
                form = dict(
                    effective_from="2026-01-01",
                    rounding="exact",
                    segments=[dict(first_weight="30", first_price=price, extra_price="0.5", **{"from": "0"})],
                )
                result.append(
                    dict(
                        id=i + 1,
                        driver_id=i or None,
                        status="active",
                        content=parse_rule_form(form)["content"],
                        revision=1,
                        **form,
                    )
                )
            return result

        def delivery_driver_names(self):
            return {1: "示例"}

        def delivery_items(self, codes):
            return {NO: {"extra_fee": "2"}}

    platform = {
        "rows": [
            dict(
                BILL_CODE=NO,
                BALANCE_TYPE=k,
                BALANCE_CUR_MONEY=v,
                BALANCE_DATE="2026-11-05",
                SETTLEMENT_WEIGHT="45.5",
                PIECE_NUMBER="2",
                BL_DEL="否",
            )
            for k, v in (("付派送费", "42"), ("付卸货费", "12"), ("派到付款", "-300"))
        ]
    }
    arrivals = dict(
        arrivals=[dict(tracking_number=NO, arrival_date="2026-11-05", delivery_method="派送")],
        missing_dates=[],
        known=[NO],
    )
    params = dict(include_types=[], exclude_types=[], value_added_types=["付卸货费"], no_fee_methods=["自提"])
    result = estimates(Finance(), arrivals, platform, {NO: 1}, params)[NO]
    assert [Decimal(result[k]) for k in ("delivery", "value", "extra", "payable", "collect")] == [
        Decimal("17.75"),
        12,
        2,
        Decimal("31.75"),
        300,
    ]
    assert result["rule"] == 2
    pickup = {**arrivals, "arrivals": [{**arrivals["arrivals"][0], "delivery_method": "自提"}]}
    changed = {**platform, "delivery_methods": {NO: {"delivery_method": "派送"}}}
    assert estimates(Finance(), pickup, changed, {NO: 1}, params)[NO] == result
    assert "reason" in estimates(Finance(), pickup, platform, {NO: 1}, params)[NO]
    history = dict(arrivals=[], missing_dates=[], known=[])
    priced = estimates(Finance(), history, {**platform, "delivery_methods": {NO: {"delivery_method": "派送"}}},
                       {NO: 1}, params)[NO]
    assert priced["date"] == "2026-11-05" and priced["dateSource"] == "settlement"
    assert priced["payable"] == result["payable"]
    self_pickup = estimates(Finance(), history, {**platform, "delivery_methods": {NO: {"delivery_method": "自提"}}},
                            {NO: 1}, params)[NO]
    assert self_pickup["delivery"] is None and Decimal(self_pickup["payable"]) == 14
    assert "reason" in estimates(Finance(), history, platform, {NO: 1}, params)[NO]
    with pytest.raises(ValueError):
        estimates(Finance(), arrivals, {}, {NO: 1}, params)


def test_driver_estimates_query_codes_across_months(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from agent import driver_fees
    from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

    requests, saved = [], []

    class Cursor:
        def execute(self, sql, args=None):
            if args:
                saved.append((args[1], json.loads(args[0])))

        def fetchall(self):
            return [dict(tracking_number=code, driver_id=1, proof_id=i) for i, code in enumerate(("A1", "A2", "A3"))]

    @contextmanager
    def connection():
        yield Cursor()

    def arrivals(codes, today):
        return {"known": ["A1", "A2"], "arrivals": [{"tracking_number": "A1", "arrival_date": "2026-01-01", "delivery_method": "自提"},
                             {"tracking_number": "A2", "arrival_date": "2026-11-01", "delivery_method": "派送"}]}

    async def read(**kwargs):
        assert kwargs["operation"] == "delivery-bill-settlements"
        return await kwargs["handler"]()

    async def settlements(params, timeout):
        requests.append(params)
        return {"rows": []}

    monkeypatch.setattr(driver_fees, "delivery_bill_settlements_async", settlements)
    monkeypatch.setattr(driver_fees, "estimates", lambda *args: {c: {"payable": "10"} for c in args[3]})
    asyncio.run(driver_fees.calculate(connection, SimpleNamespace(delivery_settings=lambda: {"no_fee_methods": ["自提"]}), arrivals,
                                      SimpleNamespace(call_read=read)))
    assert requests == [{"account_id": SETTLEMENT_ACCOUNT_ID, "codes": ["A1", "A2", "A3"],
                         "method_check_codes": ["A1", "A3"]}]
    assert saved[:2] == [("A1", {"payable": "10"}), ("A2", {"payable": "10"})]
    assert saved[2] == ("A3", {"payable": "10"})


def test_road(monkeypatch):
    pts = [
        dict(no=str(n), owner="me", proof=False, issue="", lng=111 + n / 100, lat=27, total=1, arrived=1)
        for n in (1, 2, 3)
    ]

    def fake(api, **p):
        assert api == "distance" and p["type"] == 1 and len(p["origins"].split("|")) == 2
        return {
            "status": "1",
            "info": "OK",
            "infocode": "10000",
            "results": [
                {"origin_id": 1, "dest_id": 1, "distance": 100 if "111.02" in p["destination"] else 10},
                {"origin_id": 2, "dest_id": 1, "distance": 50},
            ]
        }

    monkeypatch.setattr("shared.driver_maps.amap", fake)
    monkeypatch.setattr("shared.driver_maps.time.sleep", lambda _: None)
    assert road_order(pts, {"ids": ["1", "2", "3"]}) == {"ids": ["1", "3", "2"]}
    with pytest.raises(DriverError):
        road_order(pts, {"ids": ["1", "4"]})


@pytest.fixture
def db():
    sock = ROOT / ".task_tmp/driver-v2/test.sock"
    if os.getenv("DRIVER_DISPOSABLE_DB") != "1" or not sock.is_socket():
        pytest.skip("Set DRIVER_DISPOSABLE_DB=1 with an isolated local MySQL socket")
    name = "driver_test_" + secrets.token_hex(5)
    connect = partial(pymysql.connect, user="root", unix_socket=str(sock), charset="utf8mb4", autocommit=True)
    with connect() as con, con.cursor() as c:
        c.execute("CREATE DATABASE " + name + " CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    factory = partial(connect, database=name)
    with transaction(factory) as c:
        for filename in (
            "005_agent_runtime_state",
            "053_problem_write_intents",
            "010_daily_sign_ledger",
            "097_finance_delivery_drivers",
            "126_driver_dispatch",
            "127_driver_contacts",
            "135_driver_problem_reports",
            "136_driver_route_settings",
            "137_driver_day_handover",
        ):
            sql = (ROOT / "agent/migrations" / (filename + ".sql")).read_text().replace("{{finance_db}}.", "")
            for query in re.sub(r"(?m)^--.*$", "", sql).split(";"):
                if (
                    re.match(
                        r"(?is)^\s*CREATE TABLE IF NOT EXISTS (ronghui_problem_write_intents|waybill_data|arrival_stat_\w+|waybill_sign_events|daily_sign_\w+|finance_delivery_drivers|driver_\w+)\s*\(",
                        query,
                    )
                    or "INSERT IGNORE INTO driver_settings" in query
                    or "INSERT IGNORE INTO driver_route_settings" in query
                    or query.lstrip().startswith(("ALTER TABLE driver_events", "ALTER TABLE driver_tasks", "UPDATE driver_tasks t JOIN"))
                ):
                    c.execute(query)
        c.execute(
            "CREATE TABLE finance_delivery_bill_items (tracking_number VARCHAR(64) PRIMARY KEY, driver_id INT,status VARCHAR(20),arrival_date DATE, settlement_id INT, delivery_fee DECIMAL(20,4),value_added_total DECIMAL(20,4),extra_fee DECIMAL(20,4),payable_total DECIMAL(20,4),ronghui_detail_json JSON,driver_to_pay DECIMAL(20,4),entry_source VARCHAR(16),driver_edited BOOLEAN)"
        )
        c.execute("CREATE TABLE finance_delivery_driver_settlements (id INT,driver_id INT,status VARCHAR(12))")
        c.execute(
            "CREATE TABLE finance_delivery_driver_settlement_lines (settlement_id INT,tracking_number VARCHAR(64),delivery_fee DECIMAL(20,4),value_added_total DECIMAL(20,4),extra_fee DECIMAL(20,4),payable_total DECIMAL(20,4),to_pay_amount DECIMAL(20,4))"
        )
        c.execute("INSERT INTO finance_delivery_drivers(name,created_by) VALUES ('示例甲','test'),('示例乙','test')")
        c.execute("""INSERT INTO arrival_stat_runs(run_id,business_date,status,is_active,fingerprint)
            VALUES ('old','2026-01-01','success',1,'1'),('new','2026-01-02','success',1,'2')""")
        for code, method, num in [
            (NO, "派送", 2),
            (PART, "派送", 1),
            ("R00000008888", "自提", 2),
            ("H00000001111", "派送", 2),
            (NO + "0001", "派送", 2),
            ("R00000009999", "派送", 2),
        ]:
            c.execute(
                """INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,expected_quantity,arrived_quantity,delivery_method)
              VALUES ('old',%s,%s,2,%s,%s)""",
                (code, STATION, num, method),
            )
        c.execute("""INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,expected_quantity,arrived_quantity,delivery_method)
              VALUES ('new','R00000009999','其他站',2,2,'派送')""")
    try:
        yield factory
    finally:
        with connect() as con, con.cursor() as c:
            c.execute("DROP DATABASE " + name)


def client(db, n):
    with transaction(db) as c:
        ticket = admin(c, "activate", {"driver": n}, "admin", True)["qr"].split("|")[1]
        reply = mobile(c, "pair", {"ticket": ticket}, "")
    with pytest.raises(Unbound), transaction(db) as c:
        mobile(c, "pair", {"ticket": ticket}, "")

    def call(action, **data):
        with transaction(db) as c:
            result = mobile(
                c, action, data, "Bearer " + reply["session"],
                defer_route=True, route_connection=partial(transaction, db),
            )
        return result() if action == "route" else result

    return call


def test_geocoding_isolates_bad_address_and_preserves_office_correction(db, monkeypatch):
    # Exercise the real arrival projection and locked writeback on the disposable MySQL socket.
    connect = partial(transaction, db)
    with connect() as cur:
        for no, address in [(PART, "示例路甲"), (NO, "示例路乙")]:
            cur.execute("UPDATE arrival_stat_items SET recipient_address=%s WHERE tracking_number=%s", (address, no))
    calls = []

    def fake(api, *, address, city):
        assert api == "geocode/geo" and city == "邵阳市"
        calls.append(address)
        if address == "示例路甲":
            raise DriverError("模拟高德查询失败")
        if address == "示例路丙":
            with connect() as cur:
                admin(cur, "location", dict(no=NO, version=1, lng=111.56, lat=27.2), "desk", True)
        return {"status": "1", "info": "OK", "count": "1", "geocodes": [
            {"city": "邵阳市", "level": "门牌号", "location": "111.45,27.25"}
        ]}

    monkeypatch.setenv("AMAP_WEB_SERVICE_KEY", "mock")
    monkeypatch.setattr("shared.driver_maps.amap", fake)
    monkeypatch.setattr("shared.driver_maps.time.sleep", lambda _: None)
    locate_pending(connect, driver_rows)
    locate_pending(connect, driver_rows)
    assert calls == ["示例路甲", "示例路乙"]
    with connect() as cur:
        by_no = {r["no"]: r for r in driver_rows(cur)}
        assert by_no[PART]["lng"] is None and by_no[PART]["lat"] is None
        assert (by_no[NO]["lng"], by_no[NO]["lat"]) == (111.45, 27.25)
        cur.execute("UPDATE arrival_stat_items SET recipient_address='示例路丙' WHERE tracking_number=%s", (NO,))
    # The changed address is eligible right away, but a simultaneous manual pin takes precedence.
    locate_pending(connect, driver_rows)
    assert calls == ["示例路甲", "示例路乙", "示例路丙"]
    with connect() as cur:
        corrected = driver_rows(cur, numbers=[NO])[0]
        assert (corrected["lng"], corrected["lat"]) == (111.56, 27.2)


def test_tracking_problem_rows_require_complete_exact_results(monkeypatch):
    session = Mock()
    monkeypatch.setattr(tms.tracking, "resolve_tracking_page_url", lambda s: "https://example.invalid/tracking")
    first = dict(
        GUID="first",
        BILL_CODE=NO,
        REGISTER_DATE="2026-12-17 13:17",
        REGISTER_SITE="示例站",
        TYPE="预约派送",
        PROBLEM_CAUSE="下午送达",
        REVERSION="收到",
        BL_CHECKOK=1,
        FILE_PATH="not exposed",
    )
    second = dict(first, GUID="second", REGISTER_DATE="2026-12-18 09:05", TYPE="核对地址", BL_CHECKOK=0)
    response = session.post.return_value
    response.json.return_value = [first, second, first]
    result = tms.problem_lists(session, [NO, PART])
    assert session.post.call_args.kwargs["data"] == {"BILL_CODE": NO + "," + PART}
    assert session.post.call_args.kwargs["headers"]["Referer"] == "https://example.invalid/tracking"
    assert result[PART] == []
    assert [r["type"] for r in result[NO]] == ["核对地址", "预约派送"]
    assert result[NO][1]["status"] == "已处理完毕" and result[NO][1]["reply"] == "收到"
    assert "not exposed" not in str(result)
    for invalid in (
        {"success": False},
        {},
        [None],
        [dict(first, BILL_CODE=NO + "0001")],
        [first, dict(first, TYPE="另一类型")],
    ):
        response.json.return_value = invalid
        with pytest.raises(DriverError):
            tms.problem_lists(session, [NO])


def test_driver_problem_cards_are_scoped_and_refresh_independently(db, monkeypatch):
    from agent.driver_worker import enrich

    connect = partial(transaction, db)
    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))
    monkeypatch.setattr(tms, "query", lambda *a: {"signed": False, "pay": "0", "collect": None, "goods": "配件"})
    monkeypatch.setattr(tms, "sign_statuses", lambda s, nos: {no: dict(signed=False) for no in nos})
    source = Mock(
        return_value={
            NO: [dict(type="示例异常", reason="示例联系 199 0000 0000", reply="通知 0000-12345678")],
            PART: [],
        }
    )
    monkeypatch.setattr(tms, "problem_lists", source)
    first, other = client(db, 1), client(db, 2)

    def card(call, no=NO):
        return next(r for r in call("list")["rows"] if r["no"] == no)

    assert card(first)["problems"] is None
    enrich(connect)
    enrich(connect)
    assert source.call_count == 1
    public = card(first)
    assert public["problemTime"] and not public["problemError"]
    assert public["cod"] == public["pay"] == "0"
    assert "199" not in str(public["problems"]) and "12345678" not in str(public["problems"])
    assert card(first, PART)["problems"] == []
    first("claim", orders=[dict(no=NO, version=1)])
    assert card(first)["problems"] == source.return_value[NO]
    assert not any(r["no"] == NO for r in other("list")["rows"])
    first("release", orders=[dict(no=NO, version=2)])
    assert card(other)["problems"] == public["problems"]
    with connect() as cur:
        cur.execute("UPDATE driver_tasks SET details=JSON_SET(details,'$.problem_attempt_at',0)")
    source.side_effect = TimeoutError()
    enrich(connect)
    failed = card(other)
    assert failed["problemError"] and failed["problems"] is None and failed["goods"] == "配件"
    assert failed["pay"] == "0" and not failed["detailError"]


def test_route_batch_requires_exact_main_scans(monkeypatch):
    fetch = Mock(return_value=[
        dict(BILL_CODE=NO, SCAN_TYPE="到达"),
        dict(BILL_CODE=NO + "0001", SCAN_TYPE="签收"),
        dict(BILL_CODE=PART, SCAN_TYPE="签收"),
        dict(BILL_CODE="R00000001000", SCAN_TYPE="签收"),
        dict(BILL_CODE="R00000002000", SCAN_TYPE=None),
        dict(BILL_CODE="R000000030000001", SCAN_TYPE="签收"),
    ])
    monkeypatch.setattr(tms.tracking, "fetch_main_route_rows", fetch)
    codes = [NO, PART, "R00000002000", "R00000003000"]
    assert tms.sign_statuses(None, codes) == {NO: dict(signed=False), PART: dict(signed=True)}
    assert fetch.call_args.args[1] == ",".join(codes)


def test_latest_r13_publication_requires_complete_success_in_beijing_time():
    from shared.driver_dispatch import _latest_r13_publication

    now = dt.datetime(2026, 12, 22, 16, 24, tzinfo=ZONE)
    stamp = now.replace(tzinfo=None) - dt.timedelta(seconds=8)
    run = dict(status="success", degraded=0, r13_complete=1, completed_at=stamp)
    cur = Mock()
    cur.fetchone.return_value = run
    assert _latest_r13_publication(cur, now) == now.timestamp() - 8
    for override in (
        {"status": "running"}, {"status": "failed"}, {"degraded": 1}, {"r13_complete": 0},
        {"completed_at": None}, {"completed_at": stamp + dt.timedelta(minutes=1)},
    ):
        cur.fetchone.return_value = {**run, **override}
        assert _latest_r13_publication(cur, now) is None
    cur.fetchone.return_value = None
    assert _latest_r13_publication(cur, now) is None


def test_r13_publication_rechecks_only_stale_unsigned_outside_sheet(db, monkeypatch):
    from agent.driver_worker import enrich

    connect = partial(transaction, db)
    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))
    monkeypatch.setattr(tms, "query", Mock(side_effect=TimeoutError))
    statuses = Mock(side_effect=[{PART: dict(signed=False)}, {PART: dict(signed=True)}])
    monkeypatch.setattr(tms, "sign_statuses", statuses)
    now = dt.datetime.now(ZONE).replace(microsecond=0)
    previous = int(now.timestamp()) - 60
    published = now.replace(tzinfo=None) - dt.timedelta(seconds=30)
    with connect() as cur:
        cur.executemany(
            "INSERT INTO daily_sign_ledger(tracking_number,r13_current) VALUES(%s,%s)", [(NO, 1), (PART, 0)]
        )
        cur.executemany(
            "INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,%s)",
            [(code, json.dumps(dict(sign_attempt_at=previous, signed=False))) for code in (PART, NO)],
        )
        assert not any(j["sign_due"] for j in driver_rows(cur, for_refresh=True))
        cur.execute("""INSERT INTO daily_sign_sync_runs(run_id,started_at,completed_at,status,r13_complete)
                     VALUES('first',%s,%s,'success',1)""", (published, published))
        assert {r["no"] for r in driver_rows(cur)} == {NO, PART}
    enrich(connect)
    enrich(connect)
    assert statuses.call_count == 1 and statuses.call_args.args[1] == [PART]
    with connect() as cur:
        assert {r["no"] for r in driver_rows(cur)} == {NO, PART}
        cur.execute("UPDATE driver_tasks SET details=JSON_SET(details,'$.sign_attempt_at',%s) WHERE tracking_number=%s",
                    (previous, PART))
        cur.execute("""INSERT INTO daily_sign_sync_runs(run_id,started_at,status) VALUES('second',%s,'running')""",
                    (published,))
        assert not any(j["sign_due"] for j in driver_rows(cur, for_refresh=True))
        cur.execute("""UPDATE daily_sign_sync_runs SET status='success',r13_complete=1,completed_at=%s
                    WHERE run_id='second'""", (now.replace(tzinfo=None),))
        cur.execute("UPDATE driver_tasks SET details=JSON_SET(details,'$.sign_error',1) WHERE tracking_number=%s", (PART,))
        assert not any(j["sign_due"] for j in driver_rows(cur, for_refresh=True))
        cur.execute("UPDATE driver_tasks SET details=JSON_SET(details,'$.sign_error',0) WHERE tracking_number=%s", (PART,))
    enrich(connect)
    with connect() as cur:
        assert [r["no"] for r in driver_rows(cur)] == [NO]


def test_history_batches_continue_from_committed_progress(db, monkeypatch):
    from agent import driver_worker

    connect = partial(transaction, db)
    codes = [f"R{n:011d}" for n in range(10000, 10101)]
    with connect() as cur:
        cur.executemany(
            """INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,
            expected_quantity,arrived_quantity,delivery_method) VALUES('old',%s,%s,1,1,'派送')""",
            [(code, STATION) for code in codes],
        )
        now = dt.datetime.now(ZONE).replace(microsecond=0)
        cur.execute("INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,%s)",
                    (NO, json.dumps(dict(sign_attempt_at=int(now.timestamp()) - 30, signed=False))))
        cur.execute("""INSERT INTO daily_sign_sync_runs(run_id,started_at,completed_at,status,r13_complete)
                    VALUES('publish',%s,%s,'success',1)""", (now.replace(tzinfo=None), now.replace(tzinfo=None)))
    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))
    monkeypatch.setattr(driver_worker.time, "sleep", lambda _: None)
    monkeypatch.setattr(tms, "query", Mock(side_effect=TimeoutError))
    batches = []

    def check_batch(s, numbers):
        batches.append(numbers)
        return {no: dict(signed=True) for no in numbers}

    monkeypatch.setattr(tms, "sign_statuses", check_batch)
    driver_worker.enrich(connect)
    with connect() as cur:
        assert len(dashboard(cur)["rows"]) == 3
    driver_worker.enrich(connect)
    with connect() as cur:
        assert not dashboard(cur)["rows"]
    assert batches[0][0] == NO  # Recheck the cached negative ahead of the remaining history.
    assert [len(b) for b in batches] == [5] * 20 + [3]
    assert sorted(n for b in batches for n in b) == sorted(codes + [NO, PART])


def test_unbound_history_sync_and_later_binding(db, monkeypatch):
    from agent.driver_worker import enrich

    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))
    problems = Mock(return_value={PART: []})
    monkeypatch.setattr(tms, "problem_lists", problems)
    cargo = Mock(side_effect=lambda s, no: dict(signed=no == NO, weight="7.8", pay="23.50", collect="100"))
    monkeypatch.setattr(tms, "query", cargo)
    statuses = Mock()
    monkeypatch.setattr(tms, "sign_statuses", statuses)
    connect = partial(transaction, db)
    with connect() as cur:
        assert [r["moneyStatus"] for r in dashboard(cur)["rows"]] == ["pending", "pending"]
    enrich(connect)
    enrich(connect)
    assert sorted(c.args[1] for c in cargo.call_args_list) == sorted([NO, PART])
    statuses.assert_not_called()  # Successful detail reads included both main routes.
    problems.assert_not_called()
    with connect() as cur:
        remaining = dashboard(cur)["rows"]
        assert [(r["no"], r["weight"], r["pay"], r["cod"], r["moneyStatus"]) for r in remaining] == [
            (PART, "7.8", "23.50", "100", "ready")
        ]
    call = client(db, 1)
    with pytest.raises(DriverError):
        call("claim", orders=[dict(no=NO, version=1)])
    enrich(connect)
    assert cargo.call_count == 2
    assert problems.call_count == 1 and problems.call_args.args[1] == [PART]
    assert [r["no"] for r in call("list")["rows"]] == [PART]


@pytest.fixture
def pool_detail(db, monkeypatch):
    with transaction(db) as cur:
        cur.execute("INSERT INTO driver_tasks(tracking_number,checked_at) VALUES(%s,UTC_TIMESTAMP())", (PART,))
    session = Mock()
    order = dict(BILL_CODE=NO, DESTINATION=STATION, DISPATCH_MODE="派送", TOPAYMENT="8", GOODS_PAYMENT="0")
    session.post.return_value.status_code = 200
    session.post.return_value.json.return_value = {"success": True, "result": {"data": [order]}}
    monkeypatch.setattr(tms, "session", lambda: (session, None))
    monkeypatch.setattr(tms, "sign_statuses", lambda s, numbers: {no: dict(signed=False) for no in numbers})
    monkeypatch.setattr(tms, "problem_lists", lambda s, numbers: {no: [] for no in numbers})
    monkeypatch.setattr(tms.tracking, "fetch_main_route_rows", lambda *a, **kw: [dict(BILL_CODE=NO, SCAN_TYPE="到达")])
    return session, order


@pytest.mark.parametrize("destination,method", [("示例其他站", "派送"), (STATION, "自提")])
def test_pool_rechecks_rerouted_shipments_without_losing_history(db, pool_detail, monkeypatch, destination, method):
    from agent.driver_worker import enrich
    from shared.driver_dispatch import current

    connect = partial(transaction, db)
    history = [dict(type="示例超区", reply="已知悉")]
    call = client(db, 1)
    problems = Mock(return_value={PART: []})
    monkeypatch.setattr(tms, "problem_lists", problems)
    with connect() as cur:
        details = dict(problems=history, problem_attempt_at=1)
        cur.execute("INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,%s)", (NO, json.dumps(details)))
    session, order = pool_detail
    order.update(DESTINATION=destination, DISPATCH_MODE=method)

    # The driver's earlier consistent read must not override a newer decision on the locked task.
    with connect() as cur:
        assert {r["no"] for r in driver_rows(cur)} == {NO, PART}
        enrich(connect)
        with pytest.raises(DriverError):
            current(cur, NO, 1)
    with connect() as cur:
        assert [r["no"] for r in dashboard(cur)["rows"]] == [PART]
        assert {j["tracking_number"] for j in driver_rows(cur, for_refresh=True)} == {NO, PART}
        cur.execute("SELECT destination_station,delivery_method FROM arrival_stat_items WHERE tracking_number=%s", (NO,))
        assert cur.fetchall() == [dict(destination_station=STATION, delivery_method="派送")]
        cur.execute("UPDATE driver_tasks SET checked_at=UTC_TIMESTAMP()-INTERVAL 3 HOUR WHERE tracking_number=%s", (NO,))

    assert problems.call_args.args[1] == [PART]
    assert [r["no"] for r in call("list")["rows"]] == [PART]
    with pytest.raises(DriverError):
        call("claim", orders=[dict(no=NO, version=1)])
    with pytest.raises(DriverError, match="已改派其他网点或转自提"):
        call("contact", **_pool_dial())
    session.post.side_effect = TimeoutError
    enrich(connect)
    assert session.post.call_count == 2 and problems.call_count == 1
    assert [r["no"] for r in call("list")["rows"]] == [PART]
    with connect() as cur:
        cur.execute("SELECT details FROM driver_tasks WHERE tracking_number=%s", (NO,))
        assert json.loads(cur.fetchone()["details"])["problems"] == history
        cur.execute("UPDATE driver_tasks SET checked_at=UTC_TIMESTAMP()-INTERVAL 6 MINUTE WHERE tracking_number=%s", (NO,))
    session.post.side_effect = None
    problems.return_value = {NO: history}
    order.update(DESTINATION=STATION, DISPATCH_MODE="派送")
    enrich(connect)
    assert problems.call_args.args[1] == [NO]
    restored = next(r for r in call("list")["rows"] if r["no"] == NO)
    assert restored["pay"] == "8" and not restored["detailError"] and restored["problems"] == history


def test_rerouted_claim_stays_with_driver_until_release_and_does_not_reenter_pool(db, pool_detail):
    from agent.driver_worker import enrich

    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    _, order = pool_detail
    order["DESTINATION"] = "示例其他站"
    enrich(partial(transaction, db))
    owned = next(r for r in call("list")["rows"] if r["no"] == NO)
    assert owned["owner"] == "me" and not owned["signed"] and owned["detailError"]
    after = call("release", orders=[dict(no=NO, version=owned["version"])])
    assert [r["no"] for r in after["rows"]] == [PART]
    assert [r["no"] for r in client(db, 2)("list")["rows"]] == [PART]


@pytest.mark.parametrize("legacy", [False, True])
def test_pool_failures_back_off_and_success_resets_retries(db, pool_detail, legacy):
    from agent.driver_worker import enrich

    session, order = pool_detail
    connect = partial(transaction, db)
    order["DESTINATION"] = ""
    if legacy:
        with connect() as cur:
            cur.execute("INSERT INTO driver_tasks(tracking_number,details,checked_at) VALUES(%s,%s,UTC_TIMESTAMP())",
                        (NO, json.dumps({"error": "融辉详情待核"})))
    for elapsed, expected_calls in [(None, 1), (4, 1), (6, 2), (14, 2), (16, 3), (119, 3)]:
        if elapsed is not None:
            with connect() as cur:
                cur.execute("UPDATE driver_tasks SET checked_at=UTC_TIMESTAMP()-INTERVAL %s MINUTE WHERE tracking_number=%s",
                            (elapsed, NO))
        enrich(connect)
        assert session.post.call_count == expected_calls - int(legacy)
        with connect() as cur:
            visible = driver_rows(cur, numbers=[NO])
            assert len(visible) == 1 and visible[0]["moneyStatus"] == "failed"
    order["DESTINATION"] = STATION
    with connect() as cur:
        cur.execute("UPDATE driver_tasks SET checked_at=UTC_TIMESTAMP()-INTERVAL 121 MINUTE WHERE tracking_number=%s", (NO,))
    enrich(connect)
    assert session.post.call_count == 4 - int(legacy)
    with connect() as cur:
        assert driver_rows(cur, numbers=[NO])[0]["moneyStatus"] == "ready"
        cur.execute("SELECT details FROM driver_tasks WHERE tracking_number=%s", (NO,))
        assert "detail_failures" not in json.loads(cur.fetchone()["details"])


def test_unbound_amount_failure_does_not_disable_sign_checks_or_keep_stale_money(db, monkeypatch):
    from agent.driver_worker import enrich

    connect = partial(transaction, db)
    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))
    statuses = Mock(return_value={PART: dict(signed=False)})
    monkeypatch.setattr(tms, "sign_statuses", statuses)

    def cargo(s, no):
        if no == PART:
            raise TimeoutError
        return dict(signed=False, pay="15")  # Omitted COD is unknown, unlike a returned blank.

    monkeypatch.setattr(tms, "query", cargo)
    with connect() as cur:
        cur.execute("INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,%s)",
                    (PART, json.dumps(dict(pay="90", collect="70"))))
    enrich(connect)
    assert statuses.call_count == 1 and statuses.call_args.args[1] == [PART]
    with connect() as cur:
        assert {r["no"]: (r["pay"], r["cod"], r["moneyStatus"]) for r in dashboard(cur)["rows"]} == {
            NO: ("15", None, "incomplete"), PART: (None, None, "failed"),
        }
        cur.execute("UPDATE driver_tasks SET checked_at=UTC_TIMESTAMP()-INTERVAL 1 MINUTE WHERE tracking_number=%s", (PART,))
    retry = Mock(return_value=dict(signed=False, pay="0.00", collect="8"))
    monkeypatch.setattr(tms, "query", retry)
    enrich(connect)
    retry.assert_not_called()
    with connect() as cur:
        cur.execute("UPDATE driver_tasks SET checked_at=UTC_TIMESTAMP()-INTERVAL 6 MINUTE WHERE tracking_number=%s", (PART,))
    enrich(connect)
    assert retry.call_count == 1 and retry.call_args.args[1] == PART
    with connect() as cur:
        assert {r["no"]: (r["pay"], r["cod"], r["moneyStatus"]) for r in dashboard(cur)["rows"]} == {
            NO: ("15", None, "incomplete"), PART: ("0.00", "8", "ready"),
        }
        cur.execute("UPDATE driver_tasks SET checked_at=UTC_TIMESTAMP()-INTERVAL 3 HOUR")
    monkeypatch.setattr(tms, "query", lambda s, no: dict(signed=False, pay="0.00", collect="" if no == NO else "8"))
    enrich(connect)
    with connect() as cur:
        assert {r["no"]: (r["pay"], r["cod"], r["moneyStatus"]) for r in dashboard(cur)["rows"]} == {
            NO: ("0.00", "0", "ready"), PART: ("0.00", "8", "ready"),
        }


def test_sign_failure_partial_response_and_retry(db, monkeypatch):
    from agent.driver_worker import enrich

    connect = partial(transaction, db)
    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))
    # Isolate failed route checks from successful and still-current cargo details.
    with connect() as cur:
        cur.executemany(
            "INSERT INTO driver_tasks(tracking_number,checked_at,details) VALUES(%s,UTC_TIMESTAMP(),%s)",
            [(code, json.dumps(dict(pay="3", collect="0"))) for code in (NO, PART)],
        )
    statuses = Mock(side_effect=[TimeoutError(), {NO: dict(signed=True)}, {PART: dict(signed=True)}])
    monkeypatch.setattr(tms, "sign_statuses", statuses)
    for expected in [{NO, PART}, {PART}, set()]:
        enrich(connect)
        with connect() as cur:
            current = dashboard(cur)["rows"]
            assert {r["no"] for r in current} == expected
            assert all(r["detailError"] and not r["signed"] for r in current)
            assert all(r["moneyStatus"] == "ready" and r["pay"] == "3" for r in current)
            cur.execute("UPDATE driver_tasks SET details=JSON_SET(details,'$.sign_attempt_at',0)")
    assert statuses.call_args.args[1] == [PART]


def test_late_sign_check_cannot_overwrite_claim_or_proof(db, monkeypatch):
    from agent.driver_worker import enrich

    connect = partial(transaction, db)
    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))

    with connect() as cur:
        cur.executemany("INSERT INTO driver_tasks(tracking_number,checked_at) VALUES(%s,UTC_TIMESTAMP())",
                        [(NO,), (PART,)])

    def race(session, numbers):
        with connect() as cur:
            cur.execute("UPDATE driver_tasks SET revision=2,driver_id=1 WHERE tracking_number=%s", (NO,))
            cur.execute("UPDATE driver_tasks SET proof_id='photo' WHERE tracking_number=%s", (PART,))
        return {no: dict(signed=True) for no in numbers}

    monkeypatch.setattr(tms, "sign_statuses", race)
    enrich(connect)
    with connect() as cur:
        cur.execute("SELECT tracking_number,revision,driver_id,proof_id,details FROM driver_tasks")
        assert {r["tracking_number"]: (r["revision"], r["driver_id"], r["proof_id"], r["details"])
                for r in cur.fetchall()} == {NO: (2, 1, None, None), PART: (1, None, "photo", None)}


def test_accounts_and_claims(db):
    first, second = client(db, 1), client(db, 2)
    assert {r["no"] for r in first("list")["rows"]} == {PART, NO}

    def attempt(call):
        try:
            call("claim", orders=[{"no": NO, "version": 1}])
            return True
        except DriverError:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, [first, second])) == [False, True]
    with transaction(db) as c:
        secret = secrets.token_hex(10)
        admin(c, "account", {"driver": 1, "login": "demo-1", "password": secret}, "admin", True)
        assert mobile(c, "login", {"login": "demo-1", "password": secret}, "")["profile"] == "driver-v2-1"
        assert "error" in mobile(c, "login", {"login": "demo-1", "password": secret + "!"}, "")
        admin(c, "revoke", {"driver": 1}, "admin", True)
        assert "error" in mobile(c, "login", {"login": "demo-1", "password": secret}, "")
    with pytest.raises(Unbound):
        first("list")


def test_mobile_print_requires_a_separate_claim_by_this_driver(db):
    driver, other = client(db, 1), client(db, 2)
    for reprint in (False, True):
        with pytest.raises(DriverError, match="接单状态"):
            driver("print", orders=[dict(no=NO, version=1)], reprint=reprint, requestId=secrets.token_hex(16))
    driver("claim", orders=[dict(no=NO, version=1)])
    with pytest.raises(DriverError, match="接单状态"):
        other("print", orders=[dict(no=NO, version=2)], requestId=secrets.token_hex(16))
    with transaction(db) as cur:
        cur.execute("SELECT COUNT(*) n FROM driver_print_jobs")
        assert cur.fetchone()["n"] == 0


def test_flow(db, monkeypatch):
    z = pytest.importorskip("zxingcpp")
    from PIL import Image

    call, other = client(db, 1), client(db, 2)
    claimed = call("claim", orders=[dict(no=n, version=1) for n in (NO, PART)])["rows"]
    assert all(r["owner"] == "me" for r in claimed)
    assert not other("list")["rows"]
    key = secrets.token_hex(16)
    orders = [dict(no=n, version=2) for n in (NO, PART)]
    with transaction(db) as c:
        c.execute("SELECT COUNT(*) n FROM driver_print_jobs")
        assert c.fetchone()["n"] == 0
    for _ in range(2):
        call("print", orders=orders, requestId=key)
    with pytest.raises(DriverError):
        call("print", orders=orders, requestId=secrets.token_hex(16))
    output = []

    class Journal:
        async def call_business(self, **params):
            return {"result": await params["handler"]()}

    def send(no):
        output.append(no)
        if no == PART:
            raise TimeoutError()
        return dict(state="queued", verified=True)

    monkeypatch.setattr(tms, "print_one", send)
    for _ in range(3):
        asyncio.run(run_once(partial(transaction, db), Journal(), "print"))
    assert sorted(output) == sorted([NO, PART])
    with transaction(db) as c:
        board = dashboard(c)
        assert {r["no"]: r["print"] for r in board["rows"]} == {PART: "unknown", NO: "queued"}
        c.execute(
            "UPDATE driver_tasks SET details=%s WHERE tracking_number=%s",
            (json.dumps(dict(receipt=False, pay="0", collect="0")), NO),
        )
    image = Image.new("L", (960, 720), "white")
    barcode = Image.fromarray(z.write_barcode(z.BarcodeFormat.Code128, NO, width=800, height=220))
    image.paste(barcode, (60, 100))
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    payload = dict(
        id=secrets.token_hex(16),
        no=NO,
        version=2,
        handover="本人入户",
        sign="data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(),
    )
    with pytest.raises(DriverError):
        other("proof", **payload)
    assert call("proof", **payload)["state"] == "pilot"
    with transaction(db) as c:
        admin(c, "settings", dict(automatic=True, confirm="核对后启用"), "test-admin", True)
    assert call("proof", **payload) == {"id": payload["id"], "state": "pilot"}
    assert suggestions(db, [NO])[NO]["id"] == 1
    assert not asyncio.run(run_once(partial(transaction, db), Journal(), "sign"))
    assert call("account")["missing"] == 1
    with transaction(db) as c:
        c.execute(
            "UPDATE driver_tasks SET estimate=%s,calculated_at=UTC_TIMESTAMP() WHERE tracking_number=%s",
            (json.dumps(dict(delivery="10", value="3", extra="2", collect="75", payable="15")), NO),
        )
    preview = call("account")
    assert Decimal(preview["pending"]) == 15 and Decimal(preview["balance"]) == 0
    assert Decimal(preview["preview"]["collect"]) == 75 and len(preview["items"]) == 1
    with transaction(db) as c:
        c.execute(
            """INSERT INTO finance_delivery_bill_items VALUES (%s,1,'open','2026-01-01',NULL,10,3,2,15,%s,NULL,'manual',0)""",
            (NO, json.dumps([{"type": "派到付款", "amount": "-75"}])),
        )
    manual = call("account")
    assert manual["pending"] is None and manual["items"][0]["reason"] == "手工费用待填"
    assert manual["items"][0]["date"] == "2026-01-01"
    with transaction(db) as c:
        c.execute("UPDATE finance_delivery_bill_items SET status='confirmed',entry_source='ronghui'")
    statement = call("account")
    assert len(statement["items"]) == 1 and Decimal(statement["balance"]) == 15 and Decimal(statement["collect"]) == 75
    assert not other("account")["items"]
    with transaction(db) as c:
        c.execute("UPDATE finance_delivery_bill_items SET driver_to_pay=0")
    assert Decimal(call("account")["collect"]) == 0
    with transaction(db) as c:
        c.execute("UPDATE finance_delivery_bill_items SET driver_id=2")
    conflict = call("account")
    assert Decimal(conflict["balance"]) == 0 and conflict["items"][0]["reason"] == "财务归属待核"
    with transaction(db) as c:
        c.execute("UPDATE finance_delivery_bill_items SET driver_id=1")
        c.execute("INSERT INTO finance_delivery_driver_settlements VALUES (1,1,'settled')")
        c.execute("INSERT INTO finance_delivery_driver_settlement_lines VALUES (1,%s,10,3,2,15,75)", (NO,))
        c.execute("UPDATE finance_delivery_bill_items SET settlement_id=1")
    assert Decimal(call("account")["balance"]) == 15
    assert Decimal(call("account")["collect"]) == 75
    with transaction(db) as c:
        c.execute("UPDATE finance_delivery_driver_settlements SET status='paid'")
    assert Decimal(call("account")["balance"]) == 0


def test_unreadable_paper_and_partial_update(db):
    pytest.importorskip("zxingcpp")
    from PIL import Image, ImageDraw

    call = client(db, 1)
    call("claim", orders=[dict(no=PART, version=1)])
    with transaction(db) as c:
        c.execute(
            """INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,expected_quantity,arrived_quantity,delivery_method)
              VALUES ('new',%s,%s,2,2,'派送')""",
            (PART, STATION),
        )
    record = next(r for r in call("list")["rows"] if r["no"] == PART)
    assert record["version"] == 2 and record["partialClaim"] and record["arrived"] == 2
    picture = Image.new("L", (720, 720), "white")
    ImageDraw.Draw(picture).ellipse((30, 50, 400, 450), outline="black", width=10)
    buf = io.BytesIO()
    picture.save(buf, "JPEG")
    pid = secrets.token_hex(16)
    result = call(
        "proof", no="", version=0, id=pid, sign="data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    )
    assert result["state"] == "unmatched"
    inbox = call("list")["unmatched"]
    assert len(inbox) == 1 and inbox[0]["id"] == pid and inbox[0]["at"]
    assert not client(db, 2)("list")["unmatched"]
    with transaction(db) as c:
        assert dashboard(c)["inbox"][0]["id"] == pid
        admin(c, "match", dict(no=PART, version=2, proofId=pid), "test-admin", False)
        board = dashboard(c)
        assert not board["inbox"]
        selected = next(x for x in board["rows"] if x["no"] == PART)
        assert selected["proofState"] == "review" and selected["hasProof"]
        with pytest.raises(DriverError, match="核对后启用"):
            admin(c, "settings", dict(automatic=True, confirm=""), "test-admin", True)
        admin(c, "settings", dict(automatic=True, confirm="核对后启用"), "test-admin", True)
    assert not call("list")["unmatched"]
    retry = call(
        "proof", no="", version=0, id=pid, sign="data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    )
    assert retry == {"state": "review", "id": pid}


@pytest.mark.parametrize("disable", [False, True])
def test_admin_enable_without_pilot_only_submits_new_normal_photos_once(db, monkeypatch, disable):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    enable = dict(automatic=True, confirm="核对后启用")
    with transaction(db) as c:
        assert not dashboard(c)["automatic"]
        with pytest.raises(DriverError, match="超级管理员"):
            admin(c, "settings", enable, "operator", False)
        with pytest.raises(DriverError, match="核对后启用"):
            admin(c, "settings", dict(enable, confirm="同意"), "test-admin", True)
        admin(c, "settings", enable, "test-admin", True)
        assert dashboard(c)["automatic"]
        c.execute("SELECT action, detail FROM driver_events WHERE action IN ('settings','checked')")
        assert list(c.fetchall()) == [{"action": "settings", "detail": "正常单自动提交"}]
        c.execute(
            "UPDATE driver_tasks SET details=%s WHERE tracking_number=%s",
            (json.dumps(dict(receipt=False, pay="0", collect=None)), NO),
        )
    payload = dict(id=secrets.token_hex(16), no=NO, version=2, sign=_paper(NO), handover="本人入户")
    assert call("proof", **payload)["state"] == "ready"
    if disable:
        with transaction(db) as c:
            admin(c, "settings", dict(automatic=False), "test-admin", True)
            admin(c, "settings", enable, "test-admin", True)

    class Journal:
        async def call_business(self, **params):
            assert params["operation"] == "driver-sign"
            return {"result": await params["handler"]()}

    submit = Mock(return_value=dict(state="signed", signed=True, verified=True))
    monkeypatch.setattr(tms, "submit", submit)
    for _ in range(2):
        asyncio.run(run_once(partial(transaction, db), Journal(), "sign"))
    assert submit.call_count == (0 if disable else 1)
    assert call("proof", **payload)["state"] == ("pilot" if disable else "signed")


def test_auto_sign_unknown_never_repeats(db, monkeypatch):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    pid = secrets.token_hex(16)
    with transaction(db) as c:
        c.execute("UPDATE driver_settings SET automatic=1 WHERE id=1")
        c.execute(
            "UPDATE driver_tasks SET details=%s,proof_id=%s WHERE tracking_number=%s",
            (json.dumps(dict(receipt=False, pay="0", collect="0")), pid, NO),
        )
        c.execute(
            """INSERT INTO driver_proofs(id,tracking_number,driver_id,revision,sign_image,sign_digest,verified_code,state)
            VALUES(%s,%s,1,2,'fixture',%s,1,'ready')""",
            (pid, NO, "a" * 64),
        )
    attempts = []

    def lost(job):
        attempts.append(job["id"])
        raise TimeoutError()

    monkeypatch.setattr(tms, "submit", lost)

    class Journal:
        async def call_business(self, **kwargs):
            return {"result": await kwargs["handler"]()}

    for _ in range(2):
        asyncio.run(run_once(partial(transaction, db), Journal(), "sign"))
    assert attempts == [pid]
    assert next(r for r in call("list")["rows"] if r["no"] == NO)["proofState"] == "unknown"
    call("logout")
    with pytest.raises(Unbound):
        call("list")


def test_real_console_http_boundary(db, monkeypatch):
    from contextlib import contextmanager
    from http.server import ThreadingHTTPServer
    from types import SimpleNamespace
    from threading import Thread

    import requests
    from console.app import LocalDocFlowApp

    @contextmanager
    def connect():
        with db(cursorclass=pymysql.cursors.DictCursor) as con:
            con.begin()
            try:
                yield con
                con.commit()
            except BaseException:
                con.rollback()
                raise

    app = object.__new__(LocalDocFlowApp)
    app.repository = SimpleNamespace(connect=connect)
    app.settings = SimpleNamespace()
    app._handle_isolated_original_page_request = lambda *args, **kwargs: False
    with transaction(db) as c:
        pwd = secrets.token_hex(12)
        admin(c, "account", {"driver": 1, "login": "example", "password": pwd}, "admin", True)
    _pool_phones(db)
    with ThreadingHTTPServer(("127.0.0.1", 0), app._build_handler()) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:

            def post(action, body=None, headers=None):
                return requests.post(
                    f"http://127.0.0.1:{server.server_port}/api/driver/v1/" + action,
                    json=body or {},
                    headers=headers or {},
                    timeout=5,
                    allow_redirects=False,
                )

            assert post("list").status_code == 401
            assert post("settings").status_code >= 400
            assert post("dashboard").status_code >= 400
            assert (
                post("login", dict(login="example", password=pwd), {"Origin": "https://example.invalid"}).status_code
                >= 400
            )
            response = post("login", dict(login="example", password=pwd))
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            session = response.json().pop("session")
            headers = {"Authorization": "Bearer " + session}
            lookup = _pool_dial()
            assert post("contact", lookup).status_code == 401
            assert post("contact", lookup, {**headers, "Origin": "https://example.invalid"}).status_code >= 400
            dial = post("contact", lookup, headers)
            assert dial.status_code == 200 and dial.headers["Cache-Control"] == "no-store"
            assert dial.json()["phone"] == "10000006832"
            response = post("claim", {"orders": [{"no": NO, "version": 1}]}, headers)
            assert response.status_code == 200
            row = next(r for r in response.json()["rows"] if r["no"] == NO)
            assert row["owner"] == "me" and row["version"] == 2
            assert not {"driverId", "password", "session", "login_name", "proofId"} & set(row)
            assert response.json()["routeProtocol"] == 1
            assert response.json()["routeSettings"] == {"capacity": 6, "station": None}
            coord = dict(lng=111.23, lat=27.45)
            with transaction(db) as c:
                c.execute("UPDATE arrival_stat_items SET recipient_address='示例甲路' WHERE tracking_number=%s", (NO,))
                admin(c, "location", dict(**coord, no=NO, version=2), "test", True)
            job = dict(stops=[dict(**coord, orders=[dict(no=NO, version=2)])], returnToStation=False)
            assert post("route", dict(**job, step="check")).status_code == 401
            assert post("route", dict(**job, step="check"), headers).json()["ok"]
            assert post("route", dict(**job, step="check", padding=" " * 33000), headers).status_code == 200
            assert post("route", dict(**job, step="check", padding=" " * 524288), headers).status_code == 409

            def converted(x, y):
                # A second connection must acquire the authenticated device lock immediately.
                with transaction(db) as c:
                    c.execute("SELECT driver_id FROM driver_devices WHERE driver_id=1 FOR UPDATE NOWAIT")
                    assert c.fetchone()["driver_id"] == 1
                return coord

            monkeypatch.setattr("shared.driver_trip.phone_origin", converted)
            query = dict(**job, origin=dict(lng=111.22, lat=27.44, coordsys="gps"), step="column", dest=1)
            column = post("route", query, headers)
            assert column.status_code == 200 and column.json()["distances"] == [0, 0]
            tap = dict(kind="dial", id=secrets.token_hex(16), no=NO, version=2, at=1767225600000, opened=True)
            assert post("contact", tap).status_code == 401
            assert post("contact", tap, headers).json()["id"] == tap["id"]
            assert post("contact-image/1", {}, headers).status_code >= 400
            assert post("history", {}, headers).status_code >= 400
            assert post("history", dict(no=NO, version=2), headers).json()["events"][0]["action"] == "dial"
            invalid = post("proof", dict(no=NO, version=2, id=secrets.token_hex(16), sign="invalid"), headers)
            assert invalid.status_code == 409 and invalid.json()["code"] == "RETAKE"
            assert post("account", {"driver": 2}, headers).json()["items"] == []
            assert post("logout", {}, headers).status_code == 200
            assert post("list", {}, headers).status_code == 401
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_sign_and_receipt_require_matching_picture_types(monkeypatch):
    monkeypatch.setattr(tms, "session", lambda: (object(), None))
    monkeypatch.setattr(tms, "query", lambda *_: {"signed": True, "receipt": True})
    answer = {"BILL_CODE": NO, "PIC_TYPE": "0", "SAVE_POS": "/unauth/download/example"}

    def pictures(s, call_id, *, data, **kwargs):
        assert call_id == "FIND_PIC_SCAN_BY_BILL_CODE" and data["BILL_CODE"] == NO
        if data["PIC_TYPE"] == "1":
            return [dict(answer, BILL_CODE=NO, PIC_TYPE=1)]
        assert data["PIC_TYPE"] == "6"
        return [answer]

    monkeypatch.setattr(tms.receipts_sync, "_fetch_ronghui_find_all", pictures)
    result = tms.verify(NO, True)
    assert result["signed"] and not result["received"] and not result["verified"]
    answer.update(BILL_CODE=PART, PIC_TYPE="6")
    assert not tms.verify(NO, True)["verified"]
    answer.update(BILL_CODE=NO)
    assert tms.verify(NO, True)["verified"]
    sign = tms.TMS + "/unauth/download/example"
    other = tms.TMS + "/unauth/download/older"
    assert tms.verify(NO, True, sign_url=sign, receipt_url=sign)["verified"]
    assert not tms.verify(NO, True, sign_url=other, receipt_url=sign)["verified"]
    assert not tms.verify(NO, True, sign_url=sign, receipt_url=other)["verified"]
    monkeypatch.setattr(tms, "query", lambda *_: {"signed": True, "receipt": None})
    pending = tms.verify(NO, True, sign_url=sign, receipt_url=sign)
    assert pending["state"] == "unknown" and pending["signed"] and pending["received"]
    assert pending["reason"] == "回单要求待核" and not pending["verified"]
    assert tms.verify(NO, True, sign_url=other, receipt_url=sign)["reason"] != "回单要求待核"


def test_original_slip_and_office_selection_offline(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium needed for offline rendering")
        app = runtime.chromium.launch()
        try:
            # For this page only, inject a fake office object instead of fetching any network script.
            original = pw.Page.add_script_tag
            names = ["HPRT N31C", "大标签打印机", "大标签打印机 (副本)"]
            selectable = True

            def inject(page, *, url):
                assert url == "http://100.64.0.1:8000/CLodopfuncs.js"
                return original(
                    page,
                    content="""const printers="""
                    + json.dumps(names)
                    + """;
                const fake={GET_PRINTER_COUNT:()=>printers.length,GET_PRINTER_NAME:i=>printers[i],
                  SET_PRINTER_INDEX:i=>{window.selected=i;return """ + json.dumps(selectable) + """},
                  PRINT:()=>{if(window.selected!==1)throw Error('unexpected printer');fake.On_Return(1,true)}};
                const printer=new Proxy(fake,{get:(t,k)=>k==='VERSION'?'test':t[k]||(()=>{})});
                function getCLodop(){return printer}""",
                )

            monkeypatch.setattr(pw.Page, "add_script_tag", inject)
            monkeypatch.setenv("BOYI_DRIVER_PRINT_HOST", "100.64.0.1")
            monkeypatch.setattr(tms.labels, "ronghui_print_code", lambda html: None)
            script = "function printQS(d,title,l){l.ADD_PRINT_TEXT(1,1,10,10,title);l.ADD_PRINT_BARCODE(1,1,10,10,'128A',d.BILL_CODE)}"
            monkeypatch.setattr(tms, "COPY_HASH", tms.digest(script))
            row = {"BILL_CODE": NO}
            html = script + "function printKH(){}"
            calls = tms.delivery_calls(app, html, row, NO)
            assert tms.spool(app, calls)
            selectable = False
            with pytest.raises(DriverError, match="大标签打印机"):
                tms.spool(app, calls)
            selectable = True
            names.append("大标签打印机")
            with pytest.raises(DriverError, match="大标签打印机"):
                tms.spool(app, calls)
            names[:] = ["HPRT N31C", "大标签打印机 (副本)"]
            with pytest.raises(DriverError, match="大标签打印机"):
                tms.spool(app, calls)
            with pytest.raises(DriverError):
                tms.delivery_calls(app, html.replace("128A", "128B"), row, NO)
            with pytest.raises(DriverError):
                tms.delivery_calls(app, html, row, PART)
        finally:
            app.close()


def test_all_cargo_fields_cancel_and_assign(db, monkeypatch):
    from agent.driver_worker import enrich

    with transaction(db) as cur:
        cur.execute(
            """INSERT INTO waybill_data(tracking_number, goods_name, recipient_name,recipient_phone,
            recipient_address,settlement_weight,actual_weight,pay_on_arrival)
            VALUES(%s,'配件','示例收货人','100 0000-6832','示例园区',45.50,101,999)""",
            (NO,),
        )
    first, other = client(db, 1), client(db, 2)

    def card(call, no=NO):
        return next(r for r in call("list")["rows"] if r["no"] == no)

    public = card(first)
    assert public["phone"] == "" and public["phoneHint"] == "尾号 6832" and public["recipient"] == "示例收货人"
    assert public["pay"] is None and public["cod"] is None
    assert (public["weight"], public["goods"], public["method"], public["address"]) == (
        "45.50",
        "配件",
        "派送",
        "示例园区",
    )
    assert (card(first, PART)["total"], card(first, PART)["arrived"]) == (2, 1)
    calls = []
    monkeypatch.setattr(tms, "session", lambda: (Mock(), None))
    monkeypatch.setattr(tms, "sign_statuses", lambda s, numbers: {PART: dict(signed=False)})
    monkeypatch.setattr(tms, "problem_lists", lambda s, nos: {no: [] for no in nos})

    def fake(s, no):
        calls.append(no)
        if no == PART:
            raise TimeoutError()
        return {
            "pay": "0.00",
            "collect": "125.90",
            "recipient": "示例新收件人",
            "sender": "示例发货人",
            "senderPhones": ["10000016832"],
            "senderSite": "示例东城站",
            "senderSitePhones": ["00000026832"],
            "weight": "45.65",
            "goods": "灯具",
            "signed": False,
        }

    monkeypatch.setattr(tms, "query", fake)
    enrich(partial(transaction, db))
    assert set(calls) == {NO, PART}
    assert card(first, PART)["detailError"] and card(first, PART)["pay"] is None and card(first, PART)["cod"] is None
    assert card(first)["pay"] == "0.00" and card(first)["cod"] == "125.90"
    origin = {"sender", "senderPhones", "senderSite", "senderSitePhones"}
    assert origin.isdisjoint(card(first))
    first("claim", orders=[dict(no=NO, version=1)])
    mine = card(first)
    assert mine["phone"] == "10000006832" and mine["recipient"] == "示例新收件人"
    assert mine["goods"] == "灯具" and mine["weight"] == "45.65"
    assert (mine["sender"], mine["senderPhones"]) == ("示例发货人", ["10000016832"])
    assert (mine["senderSite"], mine["senderSitePhones"]) == ("示例东城站", ["00000026832"])
    assert all(r["no"] != NO for r in other("list")["rows"])
    with pytest.raises(DriverError):
        other("release", orders=[dict(no=NO, version=2)])
    first("release", orders=[dict(no=NO, version=2)])
    assert not card(first)["phone"] and not card(first)["owner"]
    assert origin.isdisjoint(card(first)) and origin.isdisjoint(card(other))
    other("claim", orders=[dict(no=NO, version=3)])
    with pytest.raises(DriverError):
        first("release", orders=[dict(no=NO, version=2)])
    assert card(other)["owner"] == "me"
    assert card(other)["senderPhones"] == mine["senderPhones"]
    with transaction(db) as c:
        c.execute("UPDATE driver_tasks SET print_state='sending' WHERE tracking_number=%s", (NO,))
    with pytest.raises(DriverError):
        other("release", orders=[dict(no=NO, version=4)])
    with transaction(db) as c:
        c.execute("UPDATE driver_tasks SET print_state='queued' WHERE tracking_number=%s", (NO,))
    other("release", orders=[dict(no=NO, version=4)])
    assert card(first)["print"] == "queued" and not card(first)["owner"]


def _pool_dial(no=NO, version=1):
    return dict(
        kind="dial",
        poolDial=True,
        target="recipient",
        no=no,
        version=version,
        id=secrets.token_hex(16),
        at=1767225600123,
    )


def _pool_phones(db):
    with transaction(db) as cur:
        cur.executemany(
            "INSERT INTO waybill_data(tracking_number,recipient_phone) VALUES(%s,%s)",
            [(NO, "100 0000-6832"), (PART, "10000005076")],
        )
        cur.execute(
            """INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,JSON_OBJECT(
               'senderPhones',JSON_ARRAY('10000016832'),'senderSitePhones',JSON_ARRAY('10000026832')))""",
            (NO,),
        )


def _recipient_dials(call, no=NO):
    return next(r["recipientDials"] for r in call("list")["rows"] if r["no"] == no)


def test_pool_dial_single_recipient_replay_and_office_counts(db):
    from console.services.driver_delivery import history

    _pool_phones(db)
    first, other = client(db, 1), client(db, 2)
    tap = _pool_dial()
    number = {"id": tap["id"], "phone": "10000006832", "no": NO, "version": 1}
    assert all(row["recipientDials"] == [] for row in first("list")["rows"])
    assert first("contact", **tap) == first("contact", **tap) == number
    last = _recipient_dials(first)[0]["lastId"]
    assert isinstance(last, str) and last
    for driver in (first, other):
        response = driver("list")
        assert response["poolDialProtocol"] == 1
        public = {r["no"]: r for r in response["rows"]}
        assert public[NO]["phoneHint"] == "尾号 6832" and public[PART]["phoneHint"] == "尾号 5076"
        assert public[PART]["recipientDials"] == []
        assert public[NO]["recipientDials"] == [
            dict(name="示例甲", mine=driver is first, count=1, at="01-01 08:00", state="pending", lastId=last)
        ]
        assert all(not r["phone"] and not r["owner"] and r["version"] == 1 for r in public.values())
        assert not any(p in json.dumps(response) for p in ("10000006832", "10000005076", "10000016832", "10000026832"))
        with pytest.raises(DriverError):
            driver("history", no=NO, version=1)
    with transaction(db) as cur:
        log = history(cur, NO)
        assert (log["dials"][0]["count"], log["dials"][0]["opened"]) == (1, 0)
        assert log["events"][0]["detail"].startswith("接单前 · 收货人 · ")
    with pytest.raises(DriverError):
        first("contact", **tap, opened=1)
    with transaction(db) as cur, pytest.raises(DriverError):
        driver_rows(cur, numbers=[NO, PART], pool_dial=True)
    for _ in range(2):
        assert first("contact", **tap, opened=True) == {"id": tap["id"]}
    with pytest.raises(DriverError):
        first("contact", **tap)
    with pytest.raises(DriverError):
        first("contact", **tap, opened=False)
    assert _recipient_dials(other) == [
        dict(name="示例甲", mine=False, count=1, at="01-01 08:00", state="opened", lastId=last)
    ]
    failed = dict(_pool_dial(), at=tap["at"] + 60_000)
    assert first("contact", **failed)["phone"] == number["phone"]
    assert first("contact", **failed, opened=False) == {"id": failed["id"]}
    with pytest.raises(DriverError):
        first("contact", **failed)
    (recent,) = _recipient_dials(first)
    assert recent["lastId"] != last
    assert recent == dict(name="示例甲", mine=True, count=2, at="01-01 08:01", state="failed", lastId=recent["lastId"])
    with transaction(db) as cur:
        row = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert row["dialCount"] == 2 and not row["driverId"] and row["version"] == 1
        assert not any(row[key] for key in ("print", "issue", "proof"))
        log = history(cur, NO)
        assert [(d["name"], d["count"], d["opened"]) for d in log["dials"]] == [("示例甲", 2, 1)]
        assert [e["detail"] for e in log["events"]] == ["接单前 · 收货人 · 未打开拨号", "接单前 · 收货人 · 已打开拨号"]
        assert number["phone"] not in json.dumps(log)
        cur.execute("SELECT COUNT(*) n FROM driver_print_jobs")
        assert cur.fetchone()["n"] == 0


def test_pool_dial_late_result_is_bound_to_the_original_driver_and_version(db):
    from console.services.driver_delivery import history

    _pool_phones(db)
    first, other = client(db, 1), client(db, 2)
    tap = _pool_dial()
    assert first("contact", **tap)["id"] == tap["id"]
    for wrong in (tap, dict(tap, opened=True)):
        with pytest.raises(DriverError):
            other("contact", **wrong)
    for change in (dict(no=PART), dict(version=2), dict(at=tap["at"] + 1), dict(target="sender")):
        with pytest.raises(DriverError):
            first("contact", **{**tap, **change}, opened=True)
    other("claim", orders=[dict(no=NO, version=1)])
    for driver, request in ((first, tap), (first, _pool_dial(version=2)), (other, _pool_dial(version=2))):
        with pytest.raises(DriverError):
            driver("contact", **request)
    for _ in range(2):
        assert first("contact", **tap, opened=True) == {"id": tap["id"]}
    assert other("history", no=NO, version=2)["events"] == []
    assert all(row["no"] != NO for row in first("list")["rows"])
    (previous,) = _recipient_dials(other)
    assert previous["name"] == "示例甲" and not previous["mine"] and previous["state"] == "opened"
    with pytest.raises(DriverError):
        first("contact", **dict(_call_evidence(), version=1, dialId=tap["id"]))
    with pytest.raises(DriverError):
        other("contact", **dict(_call_evidence(), dialId=tap["id"]))
    mine = next(r for r in other("list")["rows"] if r["no"] == NO)
    assert mine["owner"] == "me" and mine["version"] == 2 and not mine["issue"]
    other("release", orders=[dict(no=NO, version=2)])
    with pytest.raises(DriverError):
        first("contact", **_pool_dial(version=1))
    next_tap = _pool_dial(version=3)
    warning = other("contact", **next_tap)
    assert warning == dict(id=next_tap["id"], no=NO, version=3, changed=True, recipientDials=[previous])
    assert other("contact", **next_tap, seenOther=previous["lastId"])["phone"] == "10000006832"
    assert other("contact", **next_tap, opened=False) == {"id": next_tap["id"]}
    with transaction(db) as cur:
        assert {d["name"]: (d["count"], d["opened"]) for d in history(cur, NO)["dials"]} == {
            "示例甲": (1, 1),
            "示例乙": (1, 0),
        }
        cur.execute("SELECT COUNT(*) n FROM driver_problem_reports")
        assert cur.fetchone()["n"] == 0


def test_pool_dial_requires_fresh_other_driver_acknowledgement_before_returning_number(db):
    from console.services.driver_delivery import history

    _pool_phones(db)
    first, other = client(db, 1), client(db, 2)
    original = _pool_dial()
    first("contact", **original)
    first("contact", **original, opened=True)
    attempt = dict(_pool_dial(), at=original["at"] + 120_000)
    warning = other("contact", **attempt)
    assert warning == dict(id=attempt["id"], no=NO, version=1, changed=True, recipientDials=_recipient_dials(other))
    earlier = warning["recipientDials"][0]["lastId"]
    with pytest.raises(DriverError):
        other("contact", **attempt, opened=True)

    # Another tap while the confirmation is on screen invalidates that confirmation.
    new_tap = dict(_pool_dial(), at=original["at"] + 60_000)
    first("contact", **new_tap)
    changed = other("contact", **attempt, seenOther=earlier)
    assert changed == {**warning, "recipientDials": _recipient_dials(other)}
    (latest,) = changed["recipientDials"]
    assert latest["lastId"] != earlier and latest["count"] == 2 and latest["state"] == "pending"
    with transaction(db) as cur:
        before = history(cur, NO)
        assert [(d["name"], d["count"]) for d in before["dials"]] == [("示例甲", 2)]
    approved = dict(attempt, seenOther=latest["lastId"])
    assert other("contact", **approved) == dict(id=attempt["id"], no=NO, version=1, phone="10000006832")
    assert other("contact", **approved, opened=True) == {"id": attempt["id"]}
    summaries = _recipient_dials(other)
    assert {(r["name"], r["mine"], r["count"]) for r in summaries} == {
        ("示例甲", False, 2),
        ("示例乙", True, 1),
    }
    # The most recent self tap must not replace the other driver's confirmation token.
    self_id = next(d["lastId"] for d in summaries if d["mine"])
    again = dict(_pool_dial(), at=attempt["at"] + 60_000)
    assert other("contact", **again, seenOther=self_id) == dict(
        id=again["id"],
        no=NO,
        version=1,
        changed=True,
        recipientDials=summaries,
    )
    assert other("contact", **again, seenOther=latest["lastId"])["phone"] == "10000006832"
    assert _recipient_dials(first, PART) == []


def test_pool_dial_two_drivers_with_the_same_initial_list_only_one_gets_the_number(db):
    from console.services.driver_delivery import history

    _pool_phones(db)
    drivers = [client(db, 1), client(db, 2)]
    assert all(not _recipient_dials(driver) for driver in drivers)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(driver, "contact", **_pool_dial()) for driver in drivers]
        answers = [future.result() for future in futures]
    (success,) = [reply for reply in answers if "phone" in reply]
    (warning,) = [reply for reply in answers if reply.get("changed")]
    assert success["phone"] == "10000006832" and "phone" not in warning
    (previous,) = warning["recipientDials"]
    assert not previous["mine"] and previous["state"] == "pending" and previous["count"] == 1
    with transaction(db) as cur:
        assert len(history(cur, NO)["events"]) == 1


def test_pool_dial_excludes_sender_calls_but_keeps_recipient_history_after_release(db):
    _pool_phones(db)
    first, other = client(db, 1), client(db, 2)
    first("claim", orders=[dict(no=NO, version=1)])
    for target in ("sender", "senderSite"):
        first("contact", **dict(_pool_dial(version=2), poolDial=False, target=target, opened=True))
    assert _recipient_dials(first) == []
    first("release", orders=[dict(no=NO, version=2)])
    assert _recipient_dials(other) == []
    initial = _pool_dial(version=3)
    assert other("contact", **initial)["phone"] == "10000006832"
    other("contact", **initial, opened=False)
    other("claim", orders=[dict(no=NO, version=3)])
    regular = dict(kind="dial", no=NO, version=4, id=secrets.token_hex(16), at=initial["at"] + 60_000, opened=True)
    other("contact", **regular)
    other("release", orders=[dict(no=NO, version=4)])
    records = _recipient_dials(first)
    (last,) = records
    assert last == dict(name="示例乙", mine=False, count=2, state="opened", at="01-01 08:01", lastId=last["lastId"])
    tap = _pool_dial(version=5)
    assert first("contact", **tap) == dict(id=tap["id"], no=NO, version=5, changed=True, recipientDials=records)
    assert first("contact", **tap, seenOther=last["lastId"])["phone"] == "10000006832"


def test_pool_dial_requires_recipient_only_and_an_existing_tap_for_results(db):
    from console.services.driver_delivery import history

    _pool_phones(db)
    call = client(db, 1)
    for bad in (
        dict(target="sender"),
        dict(target="senderSite"),
        dict(screen=_call_evidence()["screen"]),
        dict(kind="contact", reason="电话不通"),
        dict(opened=True),
        dict(opened=False),
        dict(poolDial=False, opened=True),
        dict(version=2),
    ):
        with pytest.raises(DriverError):
            call("contact", **{**_pool_dial(), **bad})
    with transaction(db) as cur:
        assert not history(cur, NO)["dials"]
        cur.execute("SELECT COUNT(*) n FROM driver_event_images")
        assert cur.fetchone()["n"] == 0
    # A partially arrived shipment is visible in this pool. Calling must not claim it.
    tap = _pool_dial(PART)
    assert call("contact", **tap)["phone"] == "10000005076"
    row = next(r for r in call("list")["rows"] if r["no"] == PART)
    assert (row["arrived"], row["total"], row["owner"], row["phone"]) == (1, 2, "", "")


def test_pool_dial_revalidates_scope_signature_and_number_on_every_lookup(db):
    from console.services.driver_delivery import history

    _pool_phones(db)
    call = client(db, 1)
    excluded = ("R00000009999", "R00000008888", NO + "0001")
    with transaction(db) as cur:
        cur.executemany(
            "INSERT INTO waybill_data(tracking_number,recipient_phone) VALUES(%s,'10000008888')",
            [(no,) for no in excluded],
        )
        cur.execute(
            "UPDATE waybill_data SET recipient_phone='10000005076,10000005077' WHERE tracking_number=%s", (PART,)
        )
    for no in (*excluded, PART):
        with pytest.raises(DriverError):
            call("contact", **_pool_dial(no))
    tap = _pool_dial()
    assert call("contact", **tap)["phone"] == "10000006832"
    with transaction(db) as cur:
        cur.execute("INSERT INTO daily_sign_ledger(tracking_number,tms_signed) VALUES(%s,1)", (NO,))
    for data in (tap, _pool_dial()):
        with pytest.raises(DriverError):
            call("contact", **data)
    with transaction(db) as cur:
        assert not history(cur, PART)["dials"]
        assert history(cur, NO)["dials"][0]["count"] == 1


def test_dial_replay_reassignment_and_screenshot(db):
    from console.services.driver_delivery import history
    from PIL import Image, ImageDraw

    first, other = client(db, 1), client(db, 2)
    first("claim", orders=[dict(no=NO, version=1)])
    item = dict(no=NO, version=2, at=1767225600123, kind="dial", opened=True, id=secrets.token_hex(16))
    with pytest.raises(DriverError):
        other("contact", **item)
    for _ in range(2):
        assert first("contact", **item)["id"] == item["id"]
    with pytest.raises(DriverError):
        first("contact", **dict(item, opened=False))
    first("contact", **dict(item, id=secrets.token_hex(16), opened=False))
    screenshot = Image.new("RGB", (320, 540), "white")
    ImageDraw.Draw(screenshot).text((20, 90), "EXAMPLE CALL", fill="black")
    buf = io.BytesIO()
    screenshot.save(buf, "JPEG")
    report = dict(
        no=NO,
        version=2,
        at=item["at"] + 8000,
        kind="contact",
        dialId=item["id"],
        reason="电话不通",
        id=secrets.token_hex(16),
        screen="data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(),
    )
    with pytest.raises(DriverError):
        first("contact", **dict(report, dialId=secrets.token_hex(16)))
    with pytest.raises(DriverError):
        first("contact", **dict(report, screen="not an image"))
    assert first("contact", **report)["active"]
    assert first("contact", **report)["id"] == report["id"]
    own = first("history", no=NO, version=2)["events"]
    assert len(own) == 3 and own[0]["action"] == "contact" and own[0]["hasImage"]
    assert all(set(entry) == {"action", "detail", "at", "hasImage"} for entry in own)
    assert "data:image" not in json.dumps(own)
    with pytest.raises(DriverError):
        other("history", no=NO, version=2)
    with transaction(db) as cur:
        board = dashboard(cur)
        found = next(r for r in board["rows"] if r["no"] == NO)
        assert found["issue"] == "电话不通" and found["dialCount"] == 2 and not found["proof"]
        events = history(cur, NO)
        assert len(events["dials"]) == 1
        assert (events["dials"][0]["count"], events["dials"][0]["opened"]) == (2, 1)
        attached = [e for e in events["events"] if e["hasImage"]]
        assert len(attached) == 1 and attached[0]["actor"] == "示例甲" and attached[0]["detail"] == "电话不通"
        cur.execute("SELECT jpeg FROM driver_event_images WHERE event_id=%s", (attached[0]["id"],))
        assert cur.fetchone()["jpeg"] == buf.getvalue()
        assert not history(cur, PART)["dials"]
        assert "data:image" not in json.dumps(events)
    assert not first("account")["items"]
    first("issue", orders=[dict(no=NO, version=2)], reason="")
    first("release", orders=[dict(no=NO, version=2)])
    other("claim", orders=[dict(no=NO, version=3)])
    first("contact", **dict(item, id=secrets.token_hex(16)))
    late = dict(report, id=secrets.token_hex(16), reason="收货人要求延迟派送", screen="")
    assert not first("contact", **late)["active"]
    assert not next(r for r in other("list")["rows"] if r["no"] == NO)["issue"]
    other("contact", **dict(item, id=secrets.token_hex(16), version=4))
    with pytest.raises(DriverError):
        other("contact", **dict(late, id=secrets.token_hex(16), version=4))
    with transaction(db) as cur:
        records = history(cur, "")
        assert {d["name"]: d["count"] for d in records["dials"]} == {"示例甲": 3, "示例乙": 1}
        assert [e for e in records["events"] if e["hasImage"]] == attached
        cur.execute("SELECT COUNT(*) n FROM driver_proofs")
        assert cur.fetchone()["n"] == 0


def test_dial_origin_targets_and_legacy_totals(db):
    from console.services.driver_delivery import history

    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    tap = dict(no=NO, version=2, at=1767225600123, kind="dial", opened=True, id=secrets.token_hex(16))
    call("contact", **tap)
    sender = dict(tap, id=secrets.token_hex(16), target="sender")
    site = dict(tap, id=secrets.token_hex(16), target="senderSite", opened=False)
    for event in (sender, site, site):
        assert call("contact", **event)["id"] == event["id"]
    for wrong in ("recipient", "sender", "another", ["senderSite"]):
        with pytest.raises(DriverError):
            call("contact", **dict(site, target=wrong))
    report = dict(site, id=secrets.token_hex(16), kind="contact", dialId=site["id"], reason="电话不通")
    with pytest.raises(DriverError):
        call("contact", **dict(report, dialId=sender["id"]))
    with pytest.raises(DriverError):
        call("contact", **dict(report, reason="收货人要求延迟派送"))
    assert call("contact", **report)["active"]
    with transaction(db) as cur:
        log = history(cur, NO)
        assert (log["dials"][0]["count"], log["dials"][0]["opened"]) == (3, 2)
        assert {e["detail"] for e in log["events"] if e["action"] in ("dial", "contact")} == {
            "收货人 · 已打开拨号",
            "发货人 · 已打开拨号",
            "发货网点 · 未打开拨号",
            "发货网点 · 电话不通",
        }


def test_cancel_only_waiting_job_and_keep_receipt_of_prior_print(db):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    first = [dict(no=NO, version=2)]
    call("print", orders=first, requestId=secrets.token_hex(16))
    released = call("release", orders=first)
    row = next(r for r in released["rows"] if r["no"] == NO)
    assert row["version"] == 3 and not row["print"] and not row["owner"]
    assert not asyncio.run(run_once(partial(transaction, db), object(), "print"))
    call("claim", orders=[dict(no=NO, version=3)])
    again = [dict(no=NO, version=4)]
    call("print", orders=again, requestId=secrets.token_hex(16))
    with transaction(db) as c:
        c.execute("UPDATE driver_print_jobs SET state='queued' WHERE state='waiting'")
        c.execute("UPDATE driver_tasks SET print_state='queued' WHERE tracking_number=%s", (NO,))
    with pytest.raises(DriverError, match="打印状态已变化"):
        call("release", orders=[dict(again[0], print="waiting")])
    call("print", orders=again, requestId=secrets.token_hex(16), reprint=True)
    result = call("release", orders=[dict(again[0], print="waiting")])
    row = next(r for r in result["rows"] if r["no"] == NO)
    assert row["print"] == "queued" and not row["owner"]
    with transaction(db) as cur:
        cur.execute("SELECT state FROM driver_print_jobs ORDER BY id")
        assert [item["state"] for item in cur.fetchall()] == ["cancelled", "queued", "cancelled"]


@pytest.mark.parametrize("change", [
    {"DESTINATION": None}, {"DESTINATION": "  "}, {"DESTINATION": "未知"}, {"DESTINATION": "示例＊＊站"},
    {"DESTINATION": "未设置"}, {"DESTINATION": "请选择网点"}, {"DESTINATION": "邵阳大祥Ｓ站"},
    {"DESTINATION": "无数据"}, {"DISPATCH_MODE": None}, {"DISPATCH_MODE": "预约自提"}, {"BILL_CODE": PART},
])
def test_incomplete_detail_cannot_confirm_a_transfer(change):
    row = dict(BILL_CODE=NO, DESTINATION="示例其他站", DISPATCH_MODE="派送")
    session = Mock()
    response = session.post.return_value
    response.status_code = 200
    response.json.return_value = {"success": True, "result": {"data": [{**row, **change}]}}
    with pytest.raises(DriverError) as exc:
        tms.query(session, NO)
    assert not isinstance(exc.value, tms.OutsideDeliveryScope)


def test_uncertain_detail_response_keeps_original_scope():
    row = dict(BILL_CODE=NO, DESTINATION=STATION, DISPATCH_MODE="自提")
    session = Mock()
    response = session.post.return_value
    for code, success, data in [(302, True, [row]), (200, False, [row]), (200, "false", [row]),
                                (200, True, []), (200, True, [row, row])]:
        response.status_code = code
        response.json.return_value = {"success": success, "result": {"data": data}}
        with pytest.raises(DriverError) as exc:
            tms.query(session, NO)
        assert not isinstance(exc.value, tms.OutsideDeliveryScope)


def test_ronghui_cargo_sources_and_main_scan_only(monkeypatch):
    from types import SimpleNamespace

    order = dict(
        BILL_CODE=NO,
        DESTINATION=STATION,
        DISPATCH_MODE="派送",
        SEND_MAN="示例发货人",
        SEND_MAN_PHONE="100 0001-6832，10000016832 / 100****0000",
        SEND_SITE="示例东城站",
        REGISTER_SITE="示例登记站",
        ACCEPT_MAN="示例收货人",
        ACCEPT_MAN_PHONE="10000006832",
        ACCEPT_MAN_ADDRESS="示例园区",
        GOODS_NAME="配件",
        SETTLEMENT_WEIGHT="35.40",
        BILL_WEIGHT="18.20",
        PIECE_NUMBER=3,
        TOPAYMENT="0.00",
        GOODS_PAYMENT="127.53",
        BL_INDENTURE=0,
        R_BILLCODE=" HR000133 ",
    )

    def post(url, **options):
        assert options["data"]["billCode"] == NO and options["timeout"] > 0
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"result": {"data": [order]}})

    monkeypatch.setattr(
        tms.tracking,
        "fetch_main_route_rows",
        lambda *a, **kw: [
            dict(BILL_CODE=NO + "0001", SCAN_TYPE="签收", SCAN_SITE="示例东城站", SCAN_SITE_PHONE="00000029999"),
            dict(
                BILL_CODE=NO,
                SCAN_TYPE="到达",
                SCAN_SITE="示例中转站",
                SCAN_SITE_PHONE="00000020000",
                PRE_OR_NEXT_STATION="示例东城站",
                PRE_OR_NEXT_STATION_PHONE="0000-0026832",
            ),
            dict(
                BILL_CODE=NO,
                SCAN_TYPE="发车",
                SCAN_SITE="示例东城站",
                SCAN_SITE_PHONE="00000026832、00000026833",
                PRE_OR_NEXT_STATION="示例中转站",
                PRE_OR_NEXT_STATION_PHONE="00000020001",
            ),
            dict(BILL_CODE=NO, SCAN_TYPE="发车", SCAN_SITE="示例东城站二部", SCAN_SITE_PHONE="00000020002"),
            dict(BILL_CODE=NO, SCAN_TYPE="到达", SCAN_SITE=STATION, SCAN_SITE_PHONE="00000020003"),
            dict(BILL_CODE=PART, SCAN_TYPE="到达", SCAN_SITE=STATION, SCAN_SITE_PHONE="00000020004"),
        ],
    )
    facts = tms.query(SimpleNamespace(post=post), NO)
    assert facts["signed"] is False
    assert facts["hold"] is None
    order["WAITNOTIFY_SEND_TEXT"] = "是"
    assert tms.query(SimpleNamespace(post=post), NO)["hold"] is None
    order["WAITNOTIFY_SEND_STATUS_TEXT"] = "未放货"
    assert tms.query(SimpleNamespace(post=post), NO)["hold"] is True
    order["WAITNOTIFY_SEND_STATUS_TEXT"] = "待核实"
    assert tms.query(SimpleNamespace(post=post), NO)["hold"] is None
    order["WAITNOTIFY_SEND_TEXT"] = "否"
    assert tms.query(SimpleNamespace(post=post), NO)["hold"] is None
    del order["WAITNOTIFY_SEND_STATUS_TEXT"]
    assert tms.query(SimpleNamespace(post=post), NO)["hold"] is None
    order["WAITNOTIFY_SEND_STATUS_TEXT"] = None
    assert tms.query(SimpleNamespace(post=post), NO)["hold"] is False
    assert facts["receipt"] is True and facts["receiptCode"] == "HR000133"
    assert facts["officePhones"] == ["00000020003"]
    assert (facts["sender"], facts["senderPhones"]) == ("示例发货人", ["10000016832"])
    assert (facts["senderSite"], facts["senderSitePhones"]) == ("示例东城站", ["00000026832", "00000026833"])
    order["SEND_SITE"] = "示例西城站"
    assert tms.query(SimpleNamespace(post=post), NO)["senderSitePhones"] == []
    del order["SEND_SITE"], order["REGISTER_SITE"], order["SEND_MAN_PHONE"]
    missing = tms.query(SimpleNamespace(post=post), NO)
    assert missing["senderSite"] == "" and missing["senderPhones"] == missing["senderSitePhones"] == []
    assert (facts["recipient"], facts["phone"], facts["goods"], facts["address"]) == (
        "示例收货人",
        "10000006832",
        "配件",
        "示例园区",
    )
    assert (facts["weight"], facts["quantity"], facts["pay"], facts["collect"]) == ("35.40", 3, "0.00", "127.53")
    for value in (None, "", "   "):
        order["GOODS_PAYMENT"] = value
        assert tms.driver_cod(tms.query(SimpleNamespace(post=post), NO)) == "0"
    del order["GOODS_PAYMENT"]
    assert tms.driver_cod(tms.query(SimpleNamespace(post=post), NO)) is None
    failed = Mock()
    failed.post.return_value.status_code = 200
    failed.post.return_value.json.return_value = {"success": False, "result": {"data": [dict(order, GOODS_PAYMENT=None)]}}
    with pytest.raises(DriverError, match="查询失败"):
        tms.query(failed, NO)
    del order["SETTLEMENT_WEIGHT"]
    assert tms.query(SimpleNamespace(post=post), NO)["weight"] is None
    order["DISPATCH_MODE"] = "自提"
    with pytest.raises(DriverError):
        tms.query(SimpleNamespace(post=post), NO)


@pytest.mark.parametrize("details, accepted", [
    ({"collect": None}, True), ({"collect": " "}, True), ({"collect": "0.00"}, True),
    ({"collect": 0, "hold": None}, False), ({"collect": 0, "hold": True}, False),
    ({"collect": 0, "hold": 0}, False), ({"collect": 0, "quantity": True}, False),
    ({"collect": 0, "quantity": 1.5}, False), ({"collect": 0, "quantity": "1.5"}, False),
    ({"collect": 0, "quantity": None}, False), ({"collect": 0, "quantity": "1"}, True),
    ({}, False), ({"collect": "bad"}, False), ({"collect": -1}, False),
    ({"collect": "0.01"}, False), ({"collect": False}, False),
    ({"collect": None, "error": "融辉详情待核"}, False),
    ({"collect": "", "pay": None}, False), ({"collect": None, "pay": "2"}, False),
])
def test_agent_rechecks_live_cod_before_upload(monkeypatch, details, accepted):
    facts = dict(signed=False, hold=False, receipt=False, pay="0", quantity=1)
    facts.update(details)
    monkeypatch.setattr(tms, "session", lambda: (object(), object()))
    monkeypatch.setattr(tms, "query", lambda s, no: facts)
    verify = Mock(side_effect=DriverError("下一步核验照片"))
    monkeypatch.setattr(tms, "validate_photos", verify)
    monkeypatch.setattr(tms, "_entry", lambda *_: pytest.fail("不得访问上传页"))
    with pytest.raises(DriverError, match="下一步核验照片" if accepted else "签收条件变化"):
        tms.submit(dict(tracking_number=NO, receipt_image=None, total=1))
    assert verify.call_count == int(accepted)


@pytest.mark.parametrize(
    "result, status, accepted",
    [([], 200, True), ([{"BILL_CODE": NO}], 200, False), ([{}], 200, False),
     ({"success": False}, 200, False), (None, 200, False), ([], 302, False)],
)
def test_exception_sign_check_allows_only_confirmed_empty(result, status, accepted):
    session = Mock()
    session.post.return_value.status_code = status
    session.post.return_value.json.return_value = result
    if accepted:
        tms._check_existing_sign(session, NO)
    else:
        with pytest.raises(DriverError, match="办公室核实"):
            tms._check_existing_sign(session, NO)
    query = session.post.call_args.kwargs
    assert query["params"] == {"id": "FIND_TAB_SIGN_CHECK_STATE"} and query["data"] == {"BILL_CODE": NO}
    assert query["timeout"] and not query["allow_redirects"]


def test_unknown_release_stops_delivery_copy_before_rendering(monkeypatch):
    monkeypatch.setattr(tms, "_target", lambda *args: args)
    monkeypatch.setattr(tms, "session", lambda: (object(), None))
    monkeypatch.setattr(tms, "query", lambda *_: {"signed": False, "hold": None})
    monkeypatch.setattr(tms.labels, "_ronghui_print_page", lambda *_: pytest.fail("不得发起打印"))
    with pytest.raises(DriverError, match="放货状态不明"):
        tms.print_one(NO, host="fixture", printer="fixture")


def test_existing_abnormal_signature_blocks_all_uploads(monkeypatch):
    session = Mock()
    session.post.return_value.status_code = 200
    session.post.return_value.json.return_value = [{"BILL_CODE": NO}]
    facts = dict(signed=False, hold=False, receipt=False, pay=0, collect=None, quantity=2)
    monkeypatch.setattr(tms, "session", lambda: (session, None))
    monkeypatch.setattr(tms, "query", lambda s, no: facts)
    monkeypatch.setattr(tms, "_entry", lambda *_: pytest.fail("不得访问签收录入页"))
    sign = base64.b64decode(_paper(NO).split(",")[1])
    job = dict(tracking_number=NO, receipt_image=None, total=2, sign_image=sign, sign_digest=digest(sign))
    with pytest.raises(DriverError, match="已有异常签收记录"):
        tms.submit(job)
    session.post.assert_called_once()
    session.post.side_effect = TimeoutError()
    with pytest.raises(DriverError, match="查询失败"):
        tms.submit(job)
    large = sign + bytes(1024 * 1024)
    with pytest.raises(DriverError, match="1 MB"):
        tms.submit(dict(job, sign_image=large, sign_digest=digest(large)))
    assert session.post.call_count == 2


@pytest.mark.parametrize("unsafe", ["", "delete", "wrong-order", "wrong-sequence", "unfinished"])
def test_auto_sign_write_sequence_is_scoped_and_stops_after_rejection(monkeypatch, unsafe):
    from contextlib import nullcontext
    from types import SimpleNamespace

    s = Mock(cookies=[])
    job = dict(tracking_number=NO, name="实际司机", receipt_image=b"receipt", sign_image=b"sign", total=2)
    app = Mock()
    page = app.new_context.return_value.new_page.return_value
    monkeypatch.setattr(tms, "session", lambda: (s, None))
    monkeypatch.setattr(tms, "query", lambda *_: dict(
        signed=False, hold=False, receipt=True, pay=0, collect=None, quantity=2,
    ))
    monkeypatch.setattr(tms, "validate_photos", Mock())
    monkeypatch.setattr(tms, "_check_existing_sign", Mock())
    monkeypatch.setattr(tms, "_entry", lambda s: tms.TMS + "/widget/home")
    monkeypatch.setattr(tms, "_sign_page", lambda *_: b"reviewed")
    monkeypatch.setattr(tms, "browser", lambda: nullcontext(app))
    monkeypatch.setattr(tms, "_prepare_signature", lambda *_: "A123")
    verify = Mock(return_value={"state": "signed", "verified": True})
    monkeypatch.setattr(tms, "verify", verify)
    sent = []

    def intercept(path, op="", no=NO):
        body = json.dumps({"operationKey": op, "BILL_CODE": no})
        route = Mock(request=SimpleNamespace(method="POST", url=tms.TMS + path, post_data=body))
        page.route.call_args.args[1](route)
        if route.continue_.called:
            sent.append(op or "image")
            if unsafe != "unfinished":
                page.on.call_args.args[1](route.request)
        else:
            route.abort.assert_called_once()

    def evaluate(script, args=None):
        if args:
            assert args == [NO, "邵阳大祥S站(管理员)", "A123", True]
            return ["/unauth/download/example.jpg", "/unauth/download/second.jpg"]
        if "uploadMethod" in script:
            endpoint = "/dataOperation/saveTables"
            if unsafe == "delete":
                intercept(endpoint, "TAB_SIGN_DEL")
            if unsafe == "wrong-order":
                intercept(endpoint, "TAB_SIGN_ADD", PART)
            if unsafe == "wrong-sequence":
                intercept(endpoint, "TAB_PIC_SCAN_ADD")
            for op in ("TAB_SIGN_ADD", "TAB_PIC_SCAN_ADD", "TAB_PIC_SCAN_ADD"):
                intercept(endpoint, op)

    page.locator.return_value.set_input_files.side_effect = lambda _: intercept("/file/upload")
    page.evaluate.side_effect = evaluate
    result = tms.submit(job)
    assert job["name"] == "实际司机"
    if unsafe == "unfinished":
        assert result["state"] == "unknown" and page.wait_for_timeout.called
        verify.assert_not_called()
    elif unsafe:
        assert result["state"] == "unknown" and sent == ["image", "image"]
        verify.assert_not_called()
    else:
        assert result["state"] == "signed" and sent == [
            "image", "image", "TAB_SIGN_ADD", "TAB_PIC_SCAN_ADD", "TAB_PIC_SCAN_ADD"
        ]
        verify.assert_called_once_with(
            NO, True, sign_url=tms.TMS + "/unauth/download/example.jpg",
            receipt_url=tms.TMS + "/unauth/download/second.jpg",
        )


def test_sign_page_fingerprint_checked_before_loading(monkeypatch):
    session = Mock()
    response = session.get.return_value
    response.status_code = 200
    script = "function uploadMethod(){}"
    response.text = script + "function deleteRow(){}"
    response.content = response.text.encode()
    monkeypatch.setattr(tms, "UPLOAD_HASH", digest(script))
    assert tms._sign_page(session, "example") == response.content
    assert not session.get.call_args.kwargs["allow_redirects"]
    response.text = response.text.replace("{}", "{different()}")
    with pytest.raises(DriverError, match="已变化"):
        tms._sign_page(session, "example")
    response.status_code = 302
    with pytest.raises(DriverError, match="未加载"):
        tms._sign_page(session, "example")


def _paper(*codes):
    """Distinct grayscale documents, using actual Code128 pixels instead of mocked decoder results."""
    z = pytest.importorskip("zxingcpp")
    from PIL import Image, ImageDraw

    sheet = Image.new("L", (1100, 900), "white")
    ImageDraw.Draw(sheet).line((100, 800, 920, 835), fill="black", width=8)
    for pos, text in enumerate(codes):
        code = Image.fromarray(z.write_barcode(z.BarcodeFormat.Code128, text, width=900, height=160))
        sheet.paste(code, (80, 60 + pos * 240))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=95)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


@pytest.mark.parametrize("main", [NO, "RC0000000001", "2000000001"])
def test_strict_driver_proof_identity(main):
    h = "HR000077"
    assert proof_identity(main, h, {main, main + "0001"}, {h}) == (True, True)
    assert proof_identity(main, h, {main}, set()) == (True, False)
    assert proof_identity(main, h, {main}, {main}) == (True, False)
    assert proof_identity(main, "", {main}, {h})[1] is False
    assert proof_identity(main, h, set(), {h}) == (False, True)
    for mixed in (PART, PART + "0001", main + "ABCD"):
        with pytest.raises(DriverError) as captured:
            proof_identity(main, h, {main, mixed})
        assert captured.value.code == "RETAKE"
    with pytest.raises(DriverError, match="先拍签收单"):
        proof_identity(main, h, {h})
    for wrong in ({PART}, {PART + "0001", h}, {"HR000078"}, {h, "HR000078"}):
        with pytest.raises(DriverError) as captured:
            proof_identity(main, h, {main}, wrong)
        assert captured.value.code == "RETAKE"
    with pytest.raises(DriverError):
        proof_identity("", "", {main + "0001", PART})


def _claimed_with_receipt(db, receipt_code="HR000077"):
    call = client(db, 1)
    with transaction(db) as cur:
        cur.execute("UPDATE driver_settings SET automatic=1")
        cur.execute(
            """INSERT INTO driver_tasks(tracking_number,details) VALUES(%s,%s)""",
            (
                NO,
                json.dumps(
                    dict(receipt=True, receiptCode=receipt_code, officePhones=["00000020003"], pay=0, collect=0)
                ),
            ),
        )
    row = next(r for r in call("list")["rows"] if r["no"] == NO)
    assert not {"receiptCode", "officePhones"} & set(row)
    result = call("claim", orders=[dict(no=NO, version=1)])
    assert result["proofProtocol"] == 2
    row = next(r for r in result["rows"] if r["no"] == NO)
    assert row["receiptCode"] == receipt_code and row["officePhones"] == ["00000020003"]
    return call


def test_recognition_prefers_codes_and_rejects_ambiguous_crop(db, monkeypatch):
    call = _claimed_with_receipt(db)
    ocr = Mock(return_value=NO + "0001")
    monkeypatch.setattr("console.ocr_providers.recognize_line_number", ocr)
    assert call("recognize", crop=_paper(NO + "0001"))["no"] == NO
    with pytest.raises(DriverError, match="多票"):
        call("recognize", crop=_paper(NO, PART))
    with pytest.raises(DriverError, match="回单号不符"):
        call("recognize", crop=_paper(NO, "HR000078"))
    ocr.assert_not_called()
    assert call("recognize", crop=_paper())["no"] == NO
    ocr.assert_called_once()
    for value in (PART, NO + "ABCD", "HR000077", ""):
        ocr.return_value = value
        with pytest.raises(DriverError) as rejected:
            call("recognize", crop=_paper())
        assert rejected.value.code == "OCR_CONFLICT"


@pytest.mark.parametrize("details, state", [
    ({"collect": None}, "ready"), ({"collect": "  "}, "ready"),
    ({}, "review"), ({"collect": "invalid"}, "review"), ({"collect": "0.01"}, "review"),
    ({"collect": None, "pay": None}, "review"), ({"collect": None, "sign_error": True}, "review"),
])
def test_uploaded_proof_uses_cached_cod_without_assuming_missing_values(db, details, state):
    call = _claimed_with_receipt(db)
    cargo = dict(receipt=False, pay="0")
    cargo.update(details)
    with transaction(db) as cur:
        cur.execute("UPDATE driver_tasks SET details=%s WHERE tracking_number=%s", (json.dumps(cargo), NO))
    result = call("proof", id=secrets.token_hex(16), no=NO, version=2, sign=_paper(NO), handover="本人入户")
    assert result["state"] == state


def test_mixed_photos_rejected_and_agent_rechecks_live_receipt(db, monkeypatch):
    call = _claimed_with_receipt(db)
    normal = dict(
        id=secrets.token_hex(16), no=NO, version=2, sign=_paper(NO), receipt=_paper("HR000077"), handover="本人入户"
    )
    for invalid in [
        dict(receipt=None),
        dict(receipt=normal["sign"]),
        dict(sign=_paper(NO, PART)),
        dict(receipt=_paper("HR000078")),
        dict(receipt=_paper("HR000077", PART + "0002")),
        dict(sign=_paper(PART + "0001")),
        dict(sign=_paper(NO + "ABCD")),
    ]:
        with pytest.raises(DriverError) as rejected:
            call("proof", **{**normal, **invalid})
        assert rejected.value.code == "RETAKE"
    with pytest.raises(DriverError) as stale:
        call("proof", **dict(normal, version=1))
    assert stale.value.code == "STALE_TASK"
    assert call("proof", **normal)["state"] == "ready"
    assert call("proof", **normal)["state"] == "ready"
    with pytest.raises(DriverError) as submitted:
        call("proof", **dict(normal, id=secrets.token_hex(16)))
    assert submitted.value.code == "PROOF_EXISTS"
    assert call("history", no=NO, version=2)["events"][0]["action"] == "proof"
    with transaction(db) as cur:
        cur.execute("SELECT * FROM driver_proofs")
        job = cur.fetchone()
        assert not cur.fetchone()
    tms.validate_photos(job, {"receiptCode": "HR000077"})
    with pytest.raises(DriverError):
        tms.validate_photos(dict(job, sign_digest="a" * 64), {"receiptCode": "HR000077"})
    facts = dict(signed=False, hold=False, receipt=True, receiptCode="HR000078", pay=0, collect=0, quantity=2)
    monkeypatch.setattr(tms, "session", lambda: (object(), object()))
    monkeypatch.setattr(tms, "query", lambda s, no: facts)
    monkeypatch.setattr(tms, "_entry", lambda *_: pytest.fail("must verify again before opening upload page"))
    with pytest.raises(DriverError, match="回单号"):
        tms.submit(dict(job, total=2))


@pytest.mark.parametrize("source", ["ocr", "preview", "manual", "no_code", "no_mapping"])
def test_assisted_proof_and_missing_receipt_identity_require_review(db, source):
    call = _claimed_with_receipt(db, "" if source == "no_mapping" else "HR000077")
    pid = secrets.token_hex(16)
    payload = dict(
        id=pid,
        no=NO,
        version=2,
        sign=_paper(NO),
        handover="本人入户",
        receipt=_paper() if source == "no_code" else _paper("HR000077"),
        source="barcode" if source.startswith("no_") else source,
    )
    assert call("proof", **payload)["state"] == "review"
    before = next(r for r in call("list")["rows"] if r["no"] == NO)
    assert before["hasProof"] and not before["signed"]
    assert "receiptReviewOnly" not in before
    with transaction(db) as cur:
        office = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert office["receiptReviewOnly"] is (source in ("no_code", "no_mapping"))
        admin(cur, "retake", dict(no=NO, proofId=pid, version=2, reason="请拍清签名"), "admin", False)
    row = next(r for r in call("list")["rows"] if r["no"] == NO)
    assert row["version"] == 3 and row["retakeReason"] == "请拍清签名" and row["proofState"] == "retake"
    assert not row["proof"] and not row["hasProof"]
    assert call("history", no=NO, version=3)["events"][0]["detail"] == "办公室要求重拍 · 请拍清签名"
    with pytest.raises(DriverError):
        call("history", no=NO, version=2)
    assert (
        call(
            "proof",
            **dict(payload, id=secrets.token_hex(16), version=3, sign=_paper(NO + "0001"), receipt=_paper(NO + "0002")),
        )["state"]
        == "review"
    )
    assert not next(r for r in call("list")["rows"] if r["no"] == NO)["retakeReason"]


def test_desk_keeps_receipt_only_review_separate_from_signature_photo_work(db):
    call = _claimed_with_receipt(db)
    pid = secrets.token_hex(16)
    call("proof", id=pid, no=NO, version=2, sign=_paper(NO), receipt=_paper("HR000077"), handover="本人入户")

    with transaction(db) as cur:
        def task():
            return next(r for r in dashboard(cur)["rows"] if r["no"] == NO)

        for reason, receipt_only in [
            ("回单号待核、回单要求待核", True),
            ("融辉回单要求变化", True),
            ("回单号不符，请核对后重新拍摄", True),
            ("条码待核、回单号待核", False),
            ("这是回单，请先拍签收单", False),
            ("", False),
        ]:
            cur.execute("UPDATE driver_proofs SET state='review',reason=%s WHERE id=%s", (reason, pid))
            assert task()["receiptReviewOnly"] is receipt_only
        cur.execute("INSERT INTO daily_sign_ledger(tracking_number,tms_signed) VALUES(%s,1)", (NO,))
        cur.execute("UPDATE driver_proofs SET state='unknown',reason='请核对融辉轨迹、签收照和回单，未重提' WHERE id=%s", (pid,))
        tracked = task()
        assert tracked["signed"] and not tracked["receiptReviewOnly"]
        cur.execute("UPDATE driver_proofs SET signed_at=NOW() WHERE id=%s", (pid,))
        confirmed = task()
        assert confirmed["receiptReviewOnly"] and not confirmed["receiptSent"]
        cur.execute("UPDATE driver_proofs SET receipt_at=NOW(),reason='回单要求待核' WHERE id=%s", (pid,))
        assert task()["receiptReviewOnly"]
        cur.execute("UPDATE driver_proofs SET state='signed',reason='' WHERE id=%s", (pid,))
        done = task()
        assert done["receiptSent"] and not done["receiptReviewOnly"]
        assert done["hasReceipt"] and done["proofId"] == pid
        assert [r["no"] for r in driver_rows(cur, 1) if r["signed"]] == [NO]
        # The dashboard uses Beijing's signing day, even if MySQL stores the timestamp in UTC.
        today = dt.datetime.now(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
        cur.execute("SET time_zone = '+00:00'")
        cur.execute("UPDATE driver_proofs SET signed_at=FROM_UNIXTIME(%s) WHERE id=%s", (int(today.timestamp()), pid))
        assert task()["proofId"] == pid
        cur.execute("UPDATE driver_proofs SET signed_at=signed_at-INTERVAL 1 SECOND WHERE id=%s", (pid,))
        assert all(r["no"] != NO for r in dashboard(cur)["rows"])
        cur.execute("UPDATE arrival_stat_runs SET business_date=%s WHERE run_id='old'", (today.date(),))
        assert task()["proofId"] == pid


def test_print_receipts_are_request_scoped_and_history_is_current_assignment_only(db):
    a, b = client(db, 1), client(db, 2)
    a("claim", orders=[dict(no=NO, version=1)])
    order = dict(no=NO, version=2)
    key = secrets.token_hex(16)
    batch = dict(orders=[order], requestId=key)
    a("print", **batch)
    receipt = a("print-status", **batch)
    assert receipt == {"requestId": key, "rows": [dict(**order, found=True, print="waiting", printReason="")]}
    missing = a("print-status", orders=[order], requestId=secrets.token_hex(16))
    assert missing["rows"] == [dict(**order, found=False, print="", printReason="")]
    with pytest.raises(DriverError):
        b("print-status", **batch)
    assert [r["action"] for r in a("history", **order)["events"]] == ["print"]
    a("release", orders=[order])
    b("claim", orders=[dict(no=NO, version=3)])
    assert not b("history", no=NO, version=4)["events"]
    assert not b("print-status", orders=[dict(no=NO, version=4)], requestId=key)["rows"][0]["found"]
    for action, args in (("print-status", batch), ("history", order)):
        with pytest.raises(DriverError) as stale:
            a(action, **args)
        assert stale.value.code == "STALE_TASK"
    with transaction(db) as cur:
        cur.execute("SELECT state FROM driver_print_jobs")
        assert cur.fetchall() == [{"state": "cancelled"}]


def test_driver_overdue_by_station_date_and_external_signature_do_not_invent_photo(db):
    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    now = dt.datetime.now(ZONE).replace(tzinfo=None)
    with transaction(db) as cur:
        cur.execute("UPDATE arrival_stat_runs SET business_date=%s WHERE run_id='old'", (now.date(),))
        cur.execute("UPDATE driver_settings SET warning_minutes=20")
        cur.execute(
            "INSERT INTO daily_sign_ledger(tracking_number,r13_current,r13_plan_sign_at) VALUES(%s,1,%s)",
            (NO, now.replace(hour=0, minute=0, second=0, microsecond=0)),
        )

    def row():
        return next(r for r in call("list")["rows"] if r["no"] == NO)

    assert not row()["dueSoon"]
    with transaction(db) as cur:
        admin(cur, "settings", {"automatic": False}, "admin", True)
        cur.execute("SELECT warning_minutes FROM driver_settings")
        assert cur.fetchone()["warning_minutes"] == 20  # Obsolete column is neither used nor rewritten.
    # The ledger stores whole seconds. Fractional seconds could round up to midnight in MySQL.
    yesterday = now.replace(hour=23, minute=59, second=59, microsecond=0) - dt.timedelta(days=1)
    for due, active, expected in [
        (None, 1, False), (now + dt.timedelta(days=1), 1, False), (now, 1, False),
        (yesterday, 0, False), (yesterday, 1, True),
    ]:
        with transaction(db) as cur:
            cur.execute("UPDATE daily_sign_ledger SET r13_plan_sign_at=%s,r13_current=%s WHERE tracking_number=%s",
                        (due, active, NO))
            board = dashboard(cur)
            assert "warning" not in board
            assert next(r for r in board["rows"] if r["no"] == NO)["overdue"] is expected
        mobile_row = row()
        assert mobile_row["dueSoon"] is mobile_row["overdue"] is expected
    with transaction(db) as cur:
        cur.execute("UPDATE daily_sign_ledger SET tms_signed=1")
    assert NO not in {r["no"] for r in call("list")["rows"]}  # No sign date, no invented day.
    with transaction(db) as cur:
        cur.execute("UPDATE daily_sign_ledger SET tms_signed_at=%s", (now.replace(microsecond=0),))
    signed = row()
    assert signed["signed"] and signed["proof"] and not signed["hasProof"]
    assert not signed["dueSoon"] and not signed["overdue"]


def _call_evidence(reason="电话不通"):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (230, 420), "white").save(buf, "JPEG")
    return dict(id=secrets.token_hex(16), no=NO, version=2, at=1767225600000, kind="contact", target="recipient",
                description="示例说明，稍后再联系。", reason=reason, submitProblem=True,
                screen="data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode())


class _ProblemInvocations:
    async def call_business(self, **kw):
        assert kw["operation"] == "driver-problem" and kw["actor_id"] in {"driver:1", "admin:2"}
        assert set(kw["arguments"]) == {"tracking_number", "event"}
        result = await kw["handler"]()
        assert kw["verify"](result) == (result["state"] == "verified")
        return {"result": result}

    async def call_read(self, **kw):
        assert kw["operation"] == "driver-problem-verify"
        return await kw["handler"]()


def _run_problem(db):
    from agent.driver_reports import process_report

    return asyncio.run(process_report(partial(transaction, db), db, _ProblemInvocations()))


@pytest.mark.parametrize("reason,kind", [("电话不通", "联系不上收件人"), ("联系不上", "联系不上收件人"),
                                        ("改天送", "客户要求延迟派送"), ("收货人要求延迟派送", "客户要求延迟派送")])
def test_problem_requires_proof_consent_and_ownership(db, monkeypatch, reason, kind):
    from agent.tms_runtime import driver_problem

    call, other = client(db, 1), client(db, 2)
    assert call("list")["problemReportProtocol"] == 1
    call("claim", orders=[dict(no=NO, version=1)])
    entry = _call_evidence(reason)
    with pytest.raises(DriverError):
        other("contact", **entry)
    for delta in [dict(screen=""), dict(description=" "), dict(description="字" * 201),
                  dict(reason="地址有误"), dict(target="sender"), dict(submitProblem=1)]:
        with pytest.raises(DriverError):
            call("contact", **dict(entry, **delta))
    replies = [call("contact", **entry) for _ in range(2)]
    assert all(r["problemReportProtocol"] == 1 for r in replies)
    for delta in [dict(description="另一条说明"), dict(submitProblem=False)]:
        with pytest.raises(DriverError):
            call("contact", **dict(entry, **delta))
    with transaction(db) as cur:
        ticket, = dashboard(cur)["reports"]
        assert ticket["state"] == "ready" and ticket["problem_type"] == kind and ticket["owner_type"] == "客户原因"
        assert ticket["description"] == entry["description"] and "jpeg" not in ticket

    def execute(job, intents):
        assert job["jpeg"] == base64.b64decode(entry["screen"].split(",")[1])
        assert job["tracking_number"] == NO and job["driver_confirmed"] and job["problem_type"] == kind
        with pytest.raises(DriverError, match="正在核实融辉问题件"):
            call("issue", orders=[dict(no=NO, version=2)], reason="")
        key = digest("synthetic-test-problem")
        intents.settle(key, intents.reserve(key), "VERIFIED")
        return dict(state="verified", verified=True, guid="example-guid", reason="已核实")
    mock = Mock(side_effect=execute)
    monkeypatch.setattr(driver_problem, "publish", mock)
    assert _run_problem(db) and not _run_problem(db)
    assert mock.call_count == 1
    assert "融辉已核实" in call("history", no=NO, version=2)["events"][0]["detail"]
    with transaction(db) as cur:
        assert not dashboard(cur)["reports"]
        cur.execute("SELECT COUNT(*) n FROM driver_proofs")
        assert cur.fetchone()["n"] == 0


def test_problem_unknown_only_reads_and_cannot_replay(db, monkeypatch):
    from agent.tms_runtime import driver_problem

    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    entry = _call_evidence()
    call("contact", **entry)
    mock = Mock(return_value=dict(state="unknown", guid="example-guid", reason="未确认", verified=False))
    monkeypatch.setattr(driver_problem, "publish", mock)
    assert _run_problem(db) and not _run_problem(db)
    with transaction(db) as cur:
        ticket, = dashboard(cur)["reports"]
        assert ticket["state"] == "unknown"
        data = dict(eventId=ticket["id"], no=NO, attempt=0)
        for action in ("publishProblem", "closeProblem"):
            with pytest.raises(DriverError):
                admin(cur, action, data, "admin:2", True)
        with pytest.raises(DriverError):
            admin(cur, "verifyProblem", data, "admin:2", False)
        admin(cur, "verifyProblem", data, "admin:2", False, can_publish=True)
        with pytest.raises(DriverError):
            admin(cur, "verifyProblem", data, "admin:2", True)
    verify = Mock(return_value=dict(state="verified", verified=True, guid="example-guid"))
    monkeypatch.setattr(driver_problem, "verify", verify)
    assert _run_problem(db) and not _run_problem(db)
    assert mock.call_count == verify.call_count == 1 and verify.call_args.args[0]["guid"] == "example-guid"
    assert call("contact", **entry)["id"] == entry["id"]
    assert not _run_problem(db)


def test_problem_old_or_reassigned_only_keeps_evidence(db, monkeypatch):
    from agent.tms_runtime import driver_problem

    call, other = client(db, 1), client(db, 2)
    call("claim", orders=[dict(no=NO, version=1)])
    old = _call_evidence()
    old.pop("submitProblem")
    assert call("contact", **old)["active"]
    assert not _run_problem(db)
    call("contact", **_call_evidence())
    call("issue", orders=[dict(no=NO, version=2)], reason="")
    call("release", orders=[dict(no=NO, version=2)])
    other("claim", orders=[dict(no=NO, version=3)])
    assert not call("contact", **_call_evidence())["active"]
    publish = Mock()
    monkeypatch.setattr(driver_problem, "publish", publish)
    assert not _run_problem(db) and not publish.called
    with transaction(db) as cur:
        reports = dashboard(cur)["reports"]
        assert len(reports) == 3 and all(r["state"] == "review" for r in reports)
        assert not next(r for r in dashboard(cur)["rows"] if r["no"] == NO)["issue"]
        for r in reports:
            data = dict(eventId=r["id"], no=NO, attempt=0)
            with pytest.raises(DriverError):
                admin(cur, "publishProblem", data, "admin:2", True)
            admin(cur, "closeProblem", data, "admin:2", True)
        assert not dashboard(cur)["reports"]


def test_problem_retry_only_after_known_failure(db, monkeypatch):
    from agent.tms_runtime import driver_problem

    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    call("contact", **_call_evidence())
    publish = Mock(side_effect=[dict(state="failed", verified=False, reason="未登记"),
                                dict(state="verified", verified=True, guid="example-guid")])
    monkeypatch.setattr(driver_problem, "publish", publish)
    assert _run_problem(db) and not _run_problem(db)
    with transaction(db) as cur:
        ticket, = dashboard(cur)["reports"]
        data = dict(eventId=ticket["id"], no=NO, attempt=0)
        admin(cur, "publishProblem", data, "admin:2", True)
        with pytest.raises(DriverError):
            admin(cur, "publishProblem", data, "admin:2", True)
    assert _run_problem(db) and not _run_problem(db)
    assert publish.call_count == 2
    with transaction(db) as cur:
        assert not dashboard(cur)["reports"]


def test_unknown_problem_blocks_new_description_and_other_driver(db, monkeypatch):
    from agent.tms_runtime import driver_problem

    first, second = client(db, 1), client(db, 2)
    first("claim", orders=[dict(no=NO, version=1)])
    first("contact", **_call_evidence())
    publish = Mock(return_value=dict(state="unknown", verified=False))
    monkeypatch.setattr(driver_problem, "publish", publish)
    assert _run_problem(db)
    first("release", orders=[dict(no=NO, version=2)])
    second("claim", orders=[dict(no=NO, version=3)])
    second("contact", **dict(_call_evidence("联系不上"), version=4, description="更新说明"))
    assert not _run_problem(db)
    with transaction(db) as cur:
        assert {r["state"] for r in dashboard(cur)["reports"]} == {"unknown", "review"}
    assert publish.call_count == 1


@pytest.mark.parametrize("code,started,state", [("PLUGIN_RELEASE_HELD", None, "failed"),
                                                  ("EXECUTION_RESOURCE_BUSY", None, "failed"),
                                                  ("EXECUTION_RESOURCE_BUSY", "started", "unknown"),
                                                  ("WRITE_OUTCOME_UNKNOWN", None, "unknown")])
def test_problem_invocation_rejected_before_execution(db, code, started, state):
    from agent.driver_reports import process_report

    class Rejected:
        async def call_business(self, **kw):
            return dict(status="FAILED", error_code=code, started_at=started)

    call = client(db, 1)
    call("claim", orders=[dict(no=NO, version=1)])
    call("contact", **_call_evidence())
    assert asyncio.run(process_report(partial(transaction, db), db, Rejected()))
    with transaction(db) as cur:
        ticket, = dashboard(cur)["reports"]
        assert ticket["state"] == state

def test_pool_location_and_route_are_isolated_from_claims(db, monkeypatch):
    driver, other = client(db, 1), client(db, 2)
    assert driver("list")["poolRouteProtocol"] == 1
    with transaction(db) as c:
        c.execute("UPDATE arrival_stat_items SET recipient_address='示例街 9 号' WHERE tracking_number IN (%s,%s)", (NO, PART))
        # A previous scheduled lookup was inconclusive. The driver gets a fresh attempt.
        c.execute(
            "INSERT INTO driver_tasks(tracking_number,location,geo_at) VALUES(%s,%s,UTC_TIMESTAMP())",
            (NO, json.dumps(dict(address="示例街 9 号", version=1))),
        )
    lookup = Mock(return_value={"status": "1", "geocodes": [
        {"city": "邵阳市", "level": "门牌号", "location": "111.45,27.25"}
    ]})
    monkeypatch.setattr("shared.driver_maps.amap", lookup)
    monkeypatch.setattr("shared.driver_maps.time.sleep", lambda _: None)
    tickets = [dict(no=no, version=1) for no in (NO, PART)]
    for caller, order in zip([driver, other], tickets):
        counts = caller("route", scope="pool", step="locate", orders=[order])
        assert counts == {"located": 1, "failed": 0, "unresolved": 0}
    lookup.assert_called_once_with("geocode/geo", city="邵阳市", address="示例街 9 号")
    visible = driver("list")["rows"]
    assert len(visible) == 2 and all(not r["owner"] and r["lng"] == 111.45 for r in visible)
    body = dict(
        scope="pool", step="plan", returnToStation=False,
        stops=[dict(address="示例街 9 号", orders=tickets, lng=111.45, lat=27.25)],
        distances=[[0, 200], [None, 0]], durations=[[0, 60], [None, 0]],
    )
    assert driver("route", **body) == {"order": [1], "distance": 200, "duration": 60}
    with pytest.raises(DriverError):
        driver("route", **{**body, "step": "check"})
    other("claim", orders=[tickets[0]])
    with pytest.raises(DriverError) as stale:
        driver("route", **body)
    assert stale.value.code == "ROUTE_CHANGED"
    with pytest.raises(DriverError):
        driver("route", scope="pool", step="locate", orders=tickets)
    assert [r["no"] for r in driver("list")["rows"]] == [PART]


def test_pool_location_preserves_office_corrections_and_negative_cache(db, monkeypatch):
    driver, other = client(db, 1), client(db, 2)
    with transaction(db) as c:
        for no in (PART, NO):
            c.execute("UPDATE arrival_stat_items SET recipient_address=%s WHERE tracking_number=%s", ("测试路" + no, no))
    calls = []

    def lookup(api, *, address, city):
        calls.append(address)
        if address.endswith(NO):
            with transaction(db) as c:
                admin(c, "location", dict(no=NO, version=1, lng=111.56, lat=27.2), "desk", True)
        return {"status": "1", "geocodes": []}

    monkeypatch.setattr("shared.driver_maps.amap", lookup)
    monkeypatch.setattr("shared.driver_maps.time.sleep", lambda _: None)
    for caller in (driver, other):
        counts = caller("route", scope="pool", step="locate", orders=[dict(no=n, version=1) for n in (PART, NO)])
        assert counts == {"located": 1, "unresolved": 1, "failed": 0}
    assert len(calls) == 2
    assert {r["no"]: r["lng"] for r in driver("list")["rows"]} == {NO: 111.56, PART: None}


def test_route_depot_and_selected_delivery_checks(db):
    call, other = client(db, 1), client(db, 2)
    station = dict(lng=111.2345678, lat=27.1234567)
    coords = dict(lng=111.32, lat=27.18)
    payload = dict(automatic=False, routeSettings=dict(station=station, capacity=50))
    with pytest.raises(DriverError), transaction(db) as c:
        admin(c, "settings", payload, "test", False)
    with transaction(db) as c:
        admin(c, "settings", payload, "test", True)
        admin(c, "settings", dict(automatic=False, warning=45), "legacy", True)
        assert dashboard(c)["routeSettings"] == payload["routeSettings"]
        c.execute("UPDATE arrival_stat_items SET recipient_address='示例乙路' WHERE tracking_number=%s", (NO,))
    for invalid in [dict(station=station, capacity=0), dict(station=station, capacity=True),
                    dict(station=None, capacity=51), dict(station=dict(lng=111), capacity=1),
                    dict(station=dict(lat=111, lng=27), capacity=3)]:
        with pytest.raises(DriverError), transaction(db) as c:
            admin(c, "settings", {**payload, "routeSettings": invalid}, "test", True)
    result = call("claim", orders=[dict(no=NO, version=1)])
    assert result["routeSettings"] == payload["routeSettings"]
    with transaction(db) as c:
        admin(c, "location", dict(no=NO, version=2, **coords), "test", True)
    check = dict(step="check", stops=[dict(**coords, orders=[dict(no=NO, version=2)])],
                 returnToStation=True, station=station)
    assert call("route", **check)["ok"]
    assert call("route", **{**check, "stops": []})["ok"]
    with pytest.raises(DriverError):
        other("route", **check)
    with transaction(db) as c:
        c.execute("UPDATE driver_tasks SET issue='改天送' WHERE tracking_number=%s", (NO,))
    with pytest.raises(DriverError) as err:
        call("route", **check)
    assert err.value.code == "ROUTE_CHANGED"
    with transaction(db) as c:
        admin(c, "settings", {**payload, "routeSettings": dict(station=None, capacity=1)}, "test", True)
    assert call("list")["routeSettings"] == dict(station=None, capacity=1)
    with pytest.raises(DriverError):
        call("route", **{**check, "stops": []})


def test_midnight_twelve_bills_only_confirmed_undelivered_are_released(db):
    connect = partial(transaction, db)
    driver, other = client(db, 1), client(db, 2)
    today = dt.datetime.now(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    before = today - dt.timedelta(seconds=15)
    yesterday = before.date()
    codes = [f"R000001{i:05d}" for i in range(12)]
    with connect() as cur:
        cur.executemany("""INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,
                           expected_quantity,arrived_quantity,delivery_method) VALUES('old',%s,%s,1,1,'派送')""",
                        [(code, STATION) for code in codes])
    claimed = driver("claim", orders=[dict(no=no, version=1) for no in codes])
    assert len([r for r in claimed["rows"] if r["owner"]]) == 12
    assert claimed["businessDay"] == str(today.date()) and claimed["rolloverProtocol"] == 1
    with connect() as cur:
        cur.executemany("INSERT INTO daily_sign_ledger(tracking_number,tms_signed,tms_signed_at) VALUES(%s,1,%s)",
                        [(code, today.replace(tzinfo=None)) for code in codes[:8]])
        signed = [r for r in driver_rows(cur, 1) if r["signed"]]
        assert {r["no"] for r in signed} == set(codes[:8])
        assert all(r["signedDay"] == str(today.date()) and r["claimedDay"] == r["signedDay"] for r in signed)
        assert not any(r["owner"] for r in driver_rows(cur, 2))
        cur.execute("UPDATE driver_tasks SET claimed_day=%s", (yesterday,))
        cur.execute("UPDATE daily_sign_ledger SET tms_signed_at=%s", (before.replace(tzinfo=None),))
        entries = [dict(no=code, version=2, status="undelivered") for code in codes[8:10]]
        progress(cur, 1, dict(day=str(yesterday), progress=entries + [
            dict(no=codes[10], version=2, status="later")]), before)
    settle_day(connect, today)
    # The scheduler leaves a short window only for the two continuously observed tasks.
    with connect() as cur:
        body = dict(day=str(today.date()), previousDay=str(yesterday),
                    observedAt=int(before.timestamp() * 1000), progress=entries)
        progress(cur, 1, body, today + dt.timedelta(seconds=10))
        progress(cur, 1, body, today + dt.timedelta(seconds=20))
    settle_day(connect)
    again = driver("list")
    assert not any(r["owner"] for r in again["rows"])
    assert {r["no"] for r in again["officeTasks"]} == set(codes[-2:])
    assert {r["no"] for r in other("list")["rows"] if r["no"] in codes} == set(codes[8:10])
    with connect() as cur:
        desk = {r["no"]: r for r in dashboard(cur)["rows"] if r["handover"]}
        assert {no: r["handover"] for no, r in desk.items()} == {codes[10]: "delivered", codes[11]: "unknown"}
        assert desk[codes[11]]["canReturn"] and not desk[codes[10]]["canReturn"]
        cur.execute("SELECT action, COUNT(*) n FROM driver_events WHERE action IN ('day_release','handover') GROUP BY action")
        assert {r["action"]: r["n"] for r in cur.fetchall()} == {"day_release": 2, "handover": 2}
    for call, code in ((other, codes[8]), (driver, codes[9])):
        taken = call("claim", orders=[dict(no=code, version=3)])
        assert [r["no"] for r in taken["rows"] if r["owner"]] == [code]
        assert next(r for r in taken["rows"] if r["no"] == code)["claimedDay"] == str(today.date())


def test_stale_delivery_and_late_photo_stay_in_office_until_verified(db):
    from agent.driver_worker import reserve, finish

    connect = partial(transaction, db)
    driver, other = client(db, 1), client(db, 2)
    order = dict(no=NO, version=2)
    driver("claim", orders=[dict(no=NO, version=1)])
    with connect() as cur:
        cur.execute("UPDATE driver_settings SET automatic=1")
        cur.execute("""UPDATE driver_tasks SET claimed_day=claimed_day-INTERVAL 1 DAY,
                       details=JSON_OBJECT('receipt',false,'pay',0,'collect',0)""")
    for action in ("release", "print", "issue"):
        with pytest.raises(DriverError, match="跨天"):
            driver(action, orders=[order], requestId=secrets.token_hex(16), reason="电话不通")
    settle_day(connect)
    decision = dict(**order, handover="unknown", proofId=None, decision="return")
    with connect() as cur:
        with pytest.raises(DriverError, match="跨天"):
            admin(cur, "assign", dict(**order, driver=2), "desk", True)
        admin(cur, "handover", {**decision, "decision": "verify"}, "desk", True)
    assert driver("list")["officeTasks"] == [order] and not other("list")["officeTasks"]
    with pytest.raises(DriverError):
        other("claim", orders=[order])
    payload = dict(id=secrets.token_hex(16), **order, sign=_paper(NO), handover="本人入户")
    with pytest.raises(DriverError):
        other("proof", **payload)
    assert driver("proof", **payload)["state"] == "review"
    assert driver("proof", **payload)["state"] == "review"
    assert reserve(connect, "sign") is None
    with connect() as cur:
        with pytest.raises(DriverError, match="变化"):
            admin(cur, "handover", decision, "desk", True)
        task = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert task["driverId"] == 1 and task["handover"] == "delivered" and not task["canReturn"]
        assert task["proofId"] == payload["id"] and "跨天补传" in task["reason"]
        admin(cur, "verify", dict(**order, proofId=payload["id"]), "desk", True)
    job = reserve(connect, "sign")
    assert job["state"] == "verify"
    finish(connect, "sign", job, dict(signed=True, state="signed", signed_day=str(dt.datetime.now(ZONE).date())))
    final = driver("list")
    assert not any(r["no"] == NO for r in final["rows"]) and not final["officeTasks"]
    with connect() as cur:
        cur.execute("SELECT COUNT(*) n FROM driver_proofs")
        assert cur.fetchone()["n"] == 1
        assert not driver_rows(cur, numbers=[NO])[0]["handover"]
    assert reserve(connect, "sign") is None


def test_office_return_preserves_history_and_cannot_override_newer_assignment(db):
    connect = partial(transaction, db)
    driver, other = client(db, 1), client(db, 2)
    driver("claim", orders=[dict(no=n, version=1) for n in (NO, PART)])
    reason = "收货人要求延迟派送"
    driver("contact", **_call_evidence(reason))
    driver("issue", orders=[dict(no=PART, version=2)], reason="改天送")
    with connect() as cur:
        cur.execute("UPDATE driver_tasks SET claimed_day=claimed_day-INTERVAL 1 DAY")
        cur.execute("UPDATE driver_problem_reports SET state='verified',guid='verified-response'")
    settle_day(connect)
    assert [r["no"] for r in other("list")["rows"]] == [NO]
    decision = dict(no=PART, version=2, handover="unknown", proofId=None, decision="return")
    with connect() as cur:
        cur.execute("SELECT detail FROM driver_events WHERE tracking_number=%s AND action='contact'", (NO,))
        assert cur.fetchone()["detail"] == reason
        cur.execute("UPDATE driver_tasks SET details=JSON_OBJECT('outside_delivery',true) WHERE tracking_number=%s", (PART,))
        with pytest.raises(DriverError, match="不能退回"):
            admin(cur, "handover", decision, "desk", True)
        cur.execute("UPDATE driver_tasks SET details=NULL WHERE tracking_number=%s", (PART,))
        admin(cur, "handover", decision, "desk", True)
    other("claim", orders=[dict(no=PART, version=3)])
    with pytest.raises(DriverError), connect() as cur:
        admin(cur, "handover", decision, "desk", True)
    driver("list", progress=[dict(no=PART, version=2, status="pending")])
    assert next(r for r in other("list")["rows"] if r["no"] == PART)["later"] is False


def test_progress_on_wrong_day_offline_or_required_retake_never_releases(db):
    connect = partial(transaction, db)
    driver = client(db, 1)
    driver("claim", orders=[dict(no=n, version=1) for n in (NO, PART)])
    now = dt.datetime.now(ZONE).replace(hour=0, minute=1, second=40, microsecond=0)
    yesterday = (now - dt.timedelta(days=1)).date()
    entries = [dict(no=n, version=2, status="undelivered") for n in (NO, PART)]
    with connect() as cur:
        cur.execute("""UPDATE driver_tasks SET claimed_day=%s,delivery_progress='undelivered',seen_at=%s""",
                    (yesterday, (now.astimezone(dt.timezone.utc)-dt.timedelta(seconds=101)).replace(tzinfo=None)))
        cur.execute("""INSERT INTO driver_events(actor,action,tracking_number,task_driver_id,task_revision,detail)
                       VALUES('desk','retake',%s,1,2,'')""", (NO,))
        progress(cur, 1, dict(previousDay=str(yesterday), day=str(now.date()),
                              observedAt=int(now.timestamp()*1000), progress=entries), now)
        desk = {r["no"]: r for r in dashboard(cur)["rows"]}
        assert desk[PART]["handover"] == "unknown" and desk[NO]["handover"] == "delivered"
        assert not desk[NO]["canReturn"]
        admin(cur, "handover", dict(no=PART, version=2, proofId=None, handover="unknown", decision="delivered"),
              "desk", True)
    assert not driver("list")["rows"]


def test_sign_facts_use_station_day_and_preserve_missing_timestamp():
    for stamp, expected in (("2026-12-22 23:54:00", "2026-12-22"),
                            ("2026-12-22T16:01:02Z", "2026-12-23"), ("bad", None)):
        facts = tms._sign_facts([dict(SCAN_TYPE="签收", SCAN_DATE=stamp)])
        assert facts["signed"] is True and facts.get("signed_day") == expected


@pytest.mark.parametrize("change", ["other_site", "pickup", "missing"])
def test_handover_survives_changed_arrivals_without_readmission(db, change):
    driver, other = client(db, 1), client(db, 2)
    driver("claim", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        cur.execute("UPDATE driver_tasks SET claimed_day=claimed_day-INTERVAL 1 DAY")
        if change == "missing":
            cur.execute("UPDATE arrival_stat_runs SET is_active=0 WHERE run_id='old'")
        elif change == "pickup":
            cur.execute("UPDATE arrival_stat_items SET delivery_method='自提' WHERE tracking_number=%s", (NO,))
        else:
            cur.execute("UPDATE arrival_stat_items SET destination_station='外站' WHERE tracking_number=%s", (NO,))
    settle_day(partial(transaction, db))
    with transaction(db) as cur:
        case = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert case["handover"] == "unknown" and not case["canReturn"]
        with pytest.raises(DriverError, match="不能退回"):
            admin(cur, "handover", dict(no=NO, version=2, handover="unknown", proofId=None, decision="return"), "desk", True)
    assert not any(r["no"] == NO for r in other("list")["rows"])
    assert driver("proof", no=NO, version=2, id=secrets.token_hex(16), sign=_paper(NO))["state"] == "review"


def test_day_backfill_uses_last_assignment_and_station_date_not_last_edit(db):
    sql = (ROOT / "agent/migrations/137_driver_day_handover.sql").read_text()
    backfill = sql[sql.index("UPDATE driver_tasks"):]
    with transaction(db) as cur:
        cur.execute("SET time_zone = '+00:00'")
        cur.executemany("""INSERT INTO driver_tasks(tracking_number,driver_id,revision,updated_at)
                           VALUES(%s,1,4,'2026-12-24 10:00:00')""", [(NO,), (PART,)])
        cur.executemany("""INSERT INTO driver_events(actor,tracking_number,task_driver_id,task_revision,action,created_at)
                           VALUES('desk',%s,%s,%s,%s,%s)""", [
            (NO, 1, 2, "claim", "2026-12-22 15:59:59"), (NO, 1, 3, "assign", "2026-12-22 16:00:01"),
            (NO, 1, 4, "retake", "2026-12-23 16:00:00"), (PART, 1, 2, "claim", "2026-12-21 12:00:00"),
            (PART, 2, 3, "assign", "2026-12-22 16:00:01")])
        cur.execute(backfill)
        cur.execute(backfill)
        cur.execute("SELECT tracking_number,claimed_day,updated_at FROM driver_tasks")
        rows = {r["tracking_number"]: r for r in cur.fetchall()}
        assert rows[NO]["claimed_day"] == dt.date(2026, 12, 23)
        assert rows[NO]["updated_at"] == dt.datetime(2026, 12, 24, 10)
        assert rows[PART]["claimed_day"] is None


def test_unconfirmed_print_requires_explicit_paper_check_before_reprint(db):
    driver = client(db, 1)
    driver("claim", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        cur.execute("UPDATE driver_tasks SET print_state='unknown' WHERE tracking_number=%s", (NO,))
    order = dict(no=NO, version=2)
    job = dict(orders=[order], requestId=secrets.token_hex(16), reprint=True)
    with pytest.raises(DriverError, match="确认未出纸"):
        driver("print", **job)
    order["confirmedNoPaper"] = True
    driver("print", **job)
    driver("print", **job)
    assert driver("print-status", **job)["rows"][0]["found"]
    with transaction(db) as cur:
        cur.execute("SELECT COUNT(*) n FROM driver_print_jobs")
        assert cur.fetchone()["n"] == 1


def test_driver_cannot_undo_delivery_by_replaying_old_progress(db):
    driver = client(db, 1)
    task = dict(no=NO, version=2)
    day = driver("claim", orders=[dict(no=NO, version=1)])["businessDay"]

    def mark(status, **changes):
        reply = driver("list", day=day, progress=[dict(task, status=status, **changes)])
        return next(r for r in reply["rows"] if r["no"] == NO)["later"]

    assert mark("later") and mark("undelivered") and mark("undo", version=1)
    with pytest.raises(DriverError, match="已标记送达"):
        driver("release", orders=[task])
    assert not mark("undo")
    driver("release", orders=[task])


def test_cross_day_sign_job_is_never_replayed_and_receipt_only_still_verifies(db):
    from agent.driver_worker import reserve

    connect = partial(transaction, db)
    driver = _claimed_with_receipt(db)
    pid = secrets.token_hex(16)
    proof = dict(no=NO, version=2, id=pid, sign=_paper(NO), receipt=_paper("HR000077"), handover="本人入户")
    assert driver("proof", **proof)["state"] == "ready"
    with connect() as cur:
        cur.execute("UPDATE driver_tasks SET claimed_day=claimed_day-INTERVAL 1 DAY")
    settle_day(connect)
    assert reserve(connect, "sign") is None
    with connect() as cur:
        task = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert task["handover"] == "delivered" and task["proofState"] == "review"
        cur.execute("UPDATE driver_proofs SET state='unknown',signed_at=NOW() WHERE id=%s", (pid,))
        cur.execute("UPDATE driver_tasks SET handover='closed' WHERE tracking_number=%s", (NO,))
        task = next(r for r in dashboard(cur)["rows"] if r["no"] == NO)
        assert not task["handover"] and task["receiptReviewOnly"]
        admin(cur, "verify", dict(no=NO, version=2, proofId=pid), "desk", True)
    assert reserve(connect, "sign")["state"] == "verify"


def test_midnight_office_return_and_late_proof_cannot_both_win(db):
    from threading import Barrier

    connect = partial(transaction, db)
    driver, other = client(db, 1), client(db, 2)
    driver("claim", orders=[dict(no=NO, version=1)])
    with connect() as cur:
        cur.execute("UPDATE driver_tasks SET claimed_day=claimed_day-INTERVAL 1 DAY")
    settle_day(connect)
    meet = Barrier(2, timeout=10)
    proof = dict(id=secrets.token_hex(16), no=NO, version=2, sign=_paper(NO))

    def race(action):
        meet.wait()
        try:
            if action == "desk":
                with connect() as cur:
                    admin(cur, "handover", dict(no=NO, version=2, proofId=None, handover="unknown",
                                                 decision="return"), "desk", True)
            else:
                assert driver("proof", **proof)["state"] == "review"
        except DriverError:
            return None
        return action

    with ThreadPoolExecutor(2) as pool:
        winners = [result for result in pool.map(race, ("desk", "photo")) if result]
    assert len(winners) == 1
    with connect() as cur:
        row = driver_rows(cur, numbers=[NO])[0]
        if winners == ["photo"]:
            assert (row["handover"], row["proofId"], row["driverId"]) == ("delivered", proof["id"], 1)
        else:
            assert not row["handover"] and not row["driverId"] and not row["proofId"]
            assert row["version"] == 3
    assert any(r["no"] == NO for r in other("list")["rows"]) == (winners == ["desk"])


def test_overnight_photo_can_arrive_before_first_handoff_sweep(db):
    driver = client(db, 1)
    task = dict(no=NO, version=2)
    driver("claim", orders=[dict(no=NO, version=1)])
    with transaction(db) as cur:
        cur.execute("UPDATE driver_tasks SET claimed_day=claimed_day-INTERVAL 1 DAY")
        cur.execute("UPDATE arrival_stat_runs SET is_active=0")
    assert driver("list")["officeTasks"] == [task]
    assert driver("proof", **task, id=secrets.token_hex(16), sign=_paper(NO))["state"] == "review"
    settle_day(partial(transaction, db))
    with transaction(db) as cur:
        task = dashboard(cur)["rows"][0]
        assert task["handover"] == "delivered" and task["proofId"] and not task["canReturn"]
