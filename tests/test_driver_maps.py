"""Driver map contract tests. The simulated geocoder never opens a network connection."""

import json
from contextlib import contextmanager
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest

from shared import driver_maps as maps
from shared.driver_dispatch import DriverError


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("AMAP_WEB_SERVICE_KEY", "offline-test")
    monkeypatch.setattr(maps, "urlopen", lambda *a, **kw: pytest.fail("unexpected network request"))
    sleeps = []
    monkeypatch.setattr(maps.time, "sleep", sleeps.append)
    return sleeps


def order(number, **changes):
    row = dict(
        no=f"TEST{number}",
        version=1,
        driverId=9,
        owner="me",
        proof=False,
        issue="",
        address=f"测试街{number}号",
        lng=None,
        lat=None,
        total=2,
        arrived=2,
    )
    return {**row, **changes}


class Store:
    def __init__(self, rows):
        self.rows = rows
        self.recent = {}
        self.writes = []
        self.open = False

    @contextmanager
    def connection(self):
        assert not self.open
        self.open = True
        try:
            yield self
        finally:
            self.open = False

    def execute(self, sql, args=None):
        assert self.open
        if sql.startswith("SELECT"):
            assert "INTERVAL 10 MINUTE" in sql and "INTERVAL 1 DAY" in sql
            return
        assert sql.startswith("UPDATE driver_tasks") and "revision=%s" in sql and "proof_id IS NULL" in sql
        location, no, version = args
        geo = json.loads(location)
        row = self.current(no, version)
        assert geo["address"] == row["address"]
        row.update(lng=geo.get("lng"), lat=geo.get("lat"))
        self.writes.append(no)
        self.recent[no] = dict(tracking_number=no, location=location, cooling=True, geo_at=len(self.writes))

    def fetchall(self):
        return list(self.recent.values())

    def current(self, no, revision):
        assert self.open
        for row in self.rows:
            if row["no"] == no and row["version"] == revision:
                return row
        raise DriverError("接单状态已变化")

    def process(self):
        maps.locate_pending(self.connection, lambda cur: cur.rows)


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(maps, "current", Store.current)
    return Store([order(1), order(2)])


def point(**changes):
    return {"city": "邵阳市", "level": "门牌号", "location": "111.45,27.22", **changes}


def geo(*points):
    return {"status": "1", "info": "OK", "count": str(len(points)), "geocodes": list(points)}


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"status": "0", "geocodes": [point()]},
        {"status": "1", "geocodes": None},
        {**geo(point()), "count": "2"},
        geo(None),
        geo(point(location=None)),
        geo(point(location="abc,12")),
        geo(point(location="nan,27")),
        geo(point(location="111.45")),
        {**geo(point()), "infocode": "10003"},
    ],
)
def test_bad_geocoder_response_isolated_and_retryable(store, monkeypatch, offline, bad):
    replies = iter([bad, geo(point()), geo(point())])

    def geocode(api, **kwargs):
        assert not store.open and api == "geocode/geo"
        assert set(kwargs) == {"address", "city"} and kwargs["city"] == "邵阳市"
        return next(replies)

    monkeypatch.setattr(maps, "amap", geocode)
    store.process()
    assert store.rows[0]["lng"] is None and store.rows[1]["lng"] == 111.45
    assert store.writes == ["TEST1", "TEST2"] and offline == [0.25, 0.25]
    store.process()
    assert len(store.writes) == 2
    store.recent["TEST1"]["cooling"] = False
    store.process()
    assert store.rows[0]["lat"] == 27.22 and offline == [0.25] * 3


def test_failed_batch_does_not_starve_the_rest(store, monkeypatch, offline):
    store.rows = [order(i) for i in range(12)]

    def timeout(url, timeout):
        assert not store.open and timeout == 3
        raise TimeoutError

    monkeypatch.setattr(maps, "urlopen", timeout)
    store.process()
    assert len(store.writes) == 10 and len(offline) == 10
    for task in store.recent.values():
        task["cooling"] = False
    store.process()
    assert store.writes[10:] == ["TEST10", "TEST11"] + store.writes[:8]
    assert all(r["lng"] is None for r in store.rows)


@pytest.mark.parametrize(
    "reply",
    [
        geo(),
        geo(point(), point()),
        geo(point(city="模拟外市")),
        geo(point(level="区县")),
        geo(point(location="118,27")),
        geo(point(location="111,42")),
    ],
)
def test_uncertain_points_wait_but_address_or_claim_change_can_retry(store, monkeypatch, reply):
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: reply)
    store.process()
    assert all(r["lng"] is None for r in store.rows)
    for task in store.recent.values():
        task["cooling"] = False
    store.process()
    assert len(store.writes) == 2
    store.rows[0].update(address="测试新街1号")
    store.rows[1].update(version=2)
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: geo(point()))
    store.process()
    assert all(r["lng"] == 111.45 for r in store.rows)


@pytest.mark.parametrize(
    "change",
    [
        {"lng": 111.5, "lat": 27.25},
        {"address": "测试新街1号"},
        {"version": 2},
        {"driverId": 7},
        {"proof": True},
        {"signed": True},
        {"hasProof": True},
        {"retakeReason": "测试重拍"},
        {"proofState": "retake"},
        {"later": True},
        {"handover": "unknown"},
    ],
)
@pytest.mark.parametrize("success", [True, False])
def test_stale_lookup_never_writes_point_or_cooldown(store, monkeypatch, change, success):
    def geocode(*a, **kw):
        store.rows[0].update(change)
        return geo(point()) if success else None

    monkeypatch.setattr(maps, "amap", geocode)
    store.process()
    assert store.writes == ["TEST2"] and "TEST1" not in store.recent
    assert all(store.rows[0][key] == value for key, value in change.items())


def test_skip_delivered_or_located_and_allow_unassigned(store, monkeypatch):
    store.rows = [
        order(1, proof=True),
        order(2, signed=True),
        order(3, hasProof=True),
        order(4, lng=111.3, lat=27.6),
        order(5, address="地址待核"),
        order(6, address=""),
        order(7, owner="", driverId=None),
        order(8, retakeReason="测试重拍"),
        order(9, proofState="retake"),
    ]
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: geo(point()))
    store.process()
    assert store.writes == ["TEST7"]


def stops():
    return [order(i, lng=111 + i / 100, lat=27) for i in (1, 2, 3)]


def route(rows=None):
    return maps.road_order(rows or stops(), {"ids": ["TEST1", "TEST2", "TEST3"]})


def line(index, distance):
    return dict(origin_id=index, dest_id="1", distance=distance)


def test_matrix_maps_ids_not_response_order_and_keeps_first_stop(monkeypatch, offline):
    requests = []

    def fetch(url, timeout):
        query = parse_qs(urlsplit(url).query)
        assert timeout == 3 and urlsplit(url).path == "/v3/distance"
        assert set(query) == {"origins", "destination", "type", "key"} and query["type"] == ["1"]
        requests.append((query["origins"][0], query["destination"][0]))
        first = 90 if len(requests) == 1 else "20"
        return BytesIO(json.dumps({"status": "1", "info": "OK", "results": [line("2", 100), line(1, first)]}).encode())

    monkeypatch.setattr(maps, "urlopen", fetch)
    assert route() == {"ids": ["TEST1", "TEST3", "TEST2"]}
    a, b, c = [f"{row['lng']:.6f},27.000000" for row in stops()]
    assert requests == [(f"{a}|{c}", b), (f"{a}|{b}", c)]
    assert offline == [0.22, 0.22]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"status": "0"},
        {"info": "INVALID_USER_KEY"},
        {"infocode": "10006"},
        {"count": "1"},
        {"results": {}},
        {"results": None},
        {"results": []},
        {"results": [line(1, 10)]},
        {"results": [line(1, 10), None]},
        {"results": [line(1, 10), line(2, 20), line(1, 40)]},
        {"results": [line(1, 10), line("1", 20)]},
        {"results": [line(1, 10), {"origin_id": 2, "distance": 20}]},
    ],
)
def test_invalid_matrix_envelope_rejected(monkeypatch, bad):
    valid = {"status": "1", "results": [line(1, 1), line(2, 2)]}
    result = {**valid, **bad} if isinstance(bad, dict) and bad else bad
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: result)
    with pytest.raises(DriverError):
        route()


@pytest.mark.parametrize(
    "bad",
    [
        {"dest_id": 2},
        {"dest_id": "0"},
        {"dest_id": True},
        {"origin_id": "0"},
        {"origin_id": 3},
        {"origin_id": True},
        {"origin_id": 2.0},
        {"distance": 0},
        {"distance": None},
        {"distance": -1},
        {"distance": "NaN"},
        {"distance": " 5"},
        {"distance": 1.2},
        {"distance": True},
        {"code": "2"},
        {"info": "UNREACHABLE"},
    ],
)
def test_invalid_distance_on_later_leg_returns_no_partial_result(monkeypatch, bad):
    results = iter([[line(1, 12), line(2, 8)], [line(1, 12), {**line(2, 8), **bad}]])
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: {"status": 1, "results": next(results)})
    with pytest.raises(DriverError):
        route()


@pytest.mark.parametrize(
    "change",
    [
        {"owner": ""},
        {"proof": True},
        {"signed": True},
        {"hasProof": True},
        {"retakeReason": "测试重拍"},
        {"proofState": "retake"},
        {"later": True},
        {"handover": "unknown"},
        {"issue": "地址有误"},
        {"arrived": 1},
        {"lng": None},
        {"lng": "111.1"},
        {"lng": float("inf")},
        {"lat": float("nan")},
        {"lng": 111.0100001},
        {"lat": 0},
        {"no": "TEST1"},
    ],
)
def test_reject_invalid_or_duplicate_stop_before_query(change):
    rows = stops()
    rows[-1].update(change)
    with pytest.raises(DriverError):
        route(rows)


@pytest.mark.parametrize(
    "data", [None, [], {}, {"ids": [{}] * 2}, {"ids": ["TEST1"] * 2}, {"ids": list("abcdefghijk")}]
)
def test_reject_invalid_route_request(data):
    with pytest.raises(DriverError):
        maps.road_order(stops(), data)


def test_no_key_no_network_no_fabricated_distance(monkeypatch, store):
    monkeypatch.delenv("AMAP_WEB_SERVICE_KEY")
    store.process()
    assert not store.writes
    with pytest.raises(DriverError, match="尚未配置"):
        route()


@pytest.mark.parametrize(
    "api,exception,code",
    [
        ("distance", TimeoutError(), "ROUTE_TRANSIENT"),
        ("assistant/coordinate/convert", ConnectionResetError(), "ROUTE_TRANSIENT"),
        ("distance", ValueError(), "CONFLICT"),
        ("geocode/geo", TimeoutError(), "CONFLICT"),
    ],
)
def test_only_transient_trip_reads_are_retried(monkeypatch, api, exception, code):
    def fail(*args, **kwargs):
        raise exception

    monkeypatch.setattr(maps, "urlopen", fail)
    with pytest.raises(DriverError) as exc:
        maps.amap(api)
    assert exc.value.code == code


class PoolStore(Store):
    def projection(self, did, *, numbers):
        assert self.open and did in (7, 8)
        return [r.copy() for r in self.rows if r["no"] in numbers]

    def executemany(self, sql, args):
        assert self.open and sql.startswith("INSERT INTO driver_tasks") and "ON DUPLICATE KEY" in sql
        assert args == sorted(args)

    def execute(self, sql, args=None):
        if sql.startswith("SELECT"):
            assert self.open and "INTERVAL 10 MINUTE" in sql and "driver_id IS NULL" in sql
            assert "$.pool" in sql and "$.version" in sql
            return
        assert "driver_id IS NULL" in sql and "COALESCE(%s,UTC_TIMESTAMP())" in sql
        location, stamp, no, version = args
        super().execute(sql, (location, no, version))
        if stamp is not None:
            self.recent[no]["geo_at"] = stamp

    def fetchall(self):
        return [r for r in self.recent.values() if r["cooling"] and json.loads(r["location"]).get("pool")]

    def locate(self, *ids, did=7):
        return maps.locate_pool(self.connection, did, [{"no": f"TEST{i}", "version": 1} for i in ids])


@pytest.fixture
def pool(monkeypatch):
    public = PoolStore([order(i, owner="", driverId=None) for i in range(1, 10)])
    monkeypatch.setattr(maps, "rows", PoolStore.projection)
    return public


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        {},
        None,
        [{}],
        [{"no": "TEST1", "version": True}],
        [{"no": "TEST1", "version": 1, "address": "模拟路"}],
        [{"no": "TEST1", "version": 1}] * 2,
        [{"no": "TEST1", "version": 0}],
        [{"no": "bad", "version": 1}],
        [{"no": f"TEST{i}", "version": 1} for i in range(9)],
    ],
)
def test_pool_rejects_invalid_orders_before_network_or_db(invalid):
    with pytest.raises(DriverError):
        maps.locate_pool(lambda: pytest.fail("invalid request reached the database"), 7, invalid)


def test_pool_counts_by_ticket_deduplicates_across_batches_and_limits_payload(pool, monkeypatch, offline):
    pool.rows[0].update(arrived=1)
    pool.rows[1].update(address=pool.rows[0]["address"])
    pool.rows[2].update(address=pool.rows[0]["address"])
    pool.rows[3].update(address="地址待核")
    pool.rows[4].update(lng=111.56, lat=27.22)
    calls = []

    def geocode(api, *, address, city):
        assert not pool.open and api == "geocode/geo" and city == "邵阳市"
        calls.append(address)
        return geo(point())

    monkeypatch.setattr(maps, "amap", geocode)
    assert pool.locate(2, 1, 4, 5) == dict(located=3, unresolved=1, failed=0)
    assert pool.locate(3, did=8) == dict(located=1, unresolved=0, failed=0)
    assert calls == [pool.rows[0]["address"]] and offline == [0.25]
    assert sorted(pool.writes) == ["TEST1", "TEST2", "TEST3"]
    assert pool.rows[4]["lng"] == 111.56


def test_pool_supplements_auto_failure_without_extending_cooldown(pool, monkeypatch, offline):
    pool.rows[1]["address"] = pool.rows[0]["address"]
    pool.recent["TEST1"] = dict(location=json.dumps({"retry": True}), cooling=True)
    answers = iter([geo(point(), point()), {"status": "0"}, geo(point())])
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: next(answers))
    assert pool.locate(1, 3) == dict(located=0, unresolved=1, failed=1)
    assert pool.locate(1, 2, 3, did=8) == dict(located=0, unresolved=2, failed=1)
    assert pool.locate(1, 2, 3) == dict(located=0, unresolved=2, failed=1)
    assert pool.writes == ["TEST1", "TEST3", "TEST2"]
    assert pool.recent["TEST1"]["geo_at"] == pool.recent["TEST2"]["geo_at"] == 1
    assert offline == [0.25, 0.25]
    pool.recent["TEST3"]["cooling"] = False
    assert pool.locate(3) == dict(located=1, unresolved=0, failed=0)
    assert len(offline) == 3


@pytest.mark.parametrize(
    "changed",
    [
        {"owner": "me"},
        {"version": 2},
        {"proof": True},
        {"hasProof": True},
        {"signed": True},
        {"retakeReason": "测试重拍"},
        {"issue": "测试异常"},
        {"no": "HIDDEN"},
    ],
)
def test_pool_rechecks_visibility_and_version(pool, changed):
    pool.rows[0].update(changed)
    with pytest.raises(DriverError) as exc:
        pool.locate(1)
    assert exc.value.code == "ROUTE_CHANGED" and not pool.writes


@pytest.mark.parametrize("changed", [{"address": "新地址"}, {"owner": "me"}, {"version": 2}, {"signed": True}])
def test_pool_rejects_stale_query_before_writing(pool, changed, monkeypatch):
    def geocode(address):
        assert not pool.open
        pool.rows[0].update(changed)
        return {"lng": 111.3, "lat": 27.9}

    monkeypatch.setattr(maps, "_locate", geocode)
    with pytest.raises(DriverError) as exc:
        pool.locate(1, 2)
    assert exc.value.code == "ROUTE_CHANGED" and not pool.writes


def test_pool_office_correction_during_lookup_wins(pool, monkeypatch):
    def geocode(address):
        pool.rows[0].update(lng=111.4, lat=27.3)
        return {"lng": 111.3, "lat": 27.9}

    monkeypatch.setattr(maps, "_locate", geocode)
    assert pool.locate(1) == dict(located=1, unresolved=0, failed=0)
    assert not pool.writes and pool.rows[0]["lng"] == 111.4


def test_concurrent_pool_drivers_share_one_lookup(pool, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    entered, resume = Event(), Event()
    pool.rows[1]["address"] = pool.rows[0]["address"]

    def geocode(address):
        assert not entered.is_set() and not pool.open
        entered.set()
        assert resume.wait(3)
        return {"lng": 111.3, "lat": 27.9}

    monkeypatch.setattr(maps, "_locate", geocode)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(pool.locate, 1)
        assert entered.wait(3)
        second = executor.submit(pool.locate, 2, did=8)
        resume.set()
        assert first.result() == second.result() == dict(located=1, unresolved=0, failed=0)
