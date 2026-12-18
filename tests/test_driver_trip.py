"""Synthetic directed roads only. No API key, platform, database or real positions are needed."""

from copy import deepcopy
from itertools import pairwise, permutations
from random import Random

import pytest

from shared import driver_maps as maps
from shared import driver_trip as trip
from shared.driver_dispatch import DriverError


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: pytest.fail("unexpected outbound request"))
    monkeypatch.setattr(trip, "_next_request", 0)
    times = []
    clock = [100.0]
    monkeypatch.setattr(trip, "monotonic", lambda: clock[0])

    def advance(seconds):
        times.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(trip, "sleep", advance)
    return times


def point(i):
    return {"lng": 111 + i / 1000, "lat": 27, "no": f"SYNTH{i}", "recipient": "模拟站点"}


@pytest.mark.parametrize("info", ["ok", "OK"])
def test_gps_conversion_precision_and_minimal_payload(monkeypatch, info):
    def fake(api, **payload):
        assert api == "assistant/coordinate/convert"
        assert payload == {"locations": "111.123457,27.000000", "coordsys": "gps"}
        return {"status": "1", "info": info, "infocode": "10000", "locations": "111.123999510,26.997983001"}

    monkeypatch.setattr(maps, "amap", fake)
    origin = trip.phone_origin(111.1234567, 27)
    assert origin == {"lng": 111.124, "lat": 26.997983}
    assert all(type(v) is float for v in origin.values())


@pytest.mark.parametrize(
    "result",
    [
        None,
        {},
        {"status": "0"},
        {"info": "INVALID_USER_KEY"},
        {"infocode": "10003"},
        {"locations": None},
        {"locations": ["111", "27"]},
        {"locations": "111,27;111,27"},
        {"locations": "111"},
        {"locations": "?,27"},
        {"locations": "nan,27"},
        {"locations": "27,111"},
        {"locations": "120,30"},
    ],
)
def test_invalid_gps_response_never_reuses_raw_fix(monkeypatch, result):
    data = {**{"status": 1, "locations": "111,27"}, **result} if result else result
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: data)
    with pytest.raises(DriverError):
        trip.phone_origin(111, 27)


@pytest.mark.parametrize("coord", [None, True, "111", float("nan"), float("inf"), 0, 180])
def test_invalid_coordinate_rejected_before_outbound_call(coord):
    with pytest.raises(DriverError):
        trip.phone_origin(coord, 27)
    with pytest.raises(DriverError):
        trip.matrix_column([point(0), {"lng": 111, "lat": coord}], 1)


def _measure(order, distances, durations, back):
    path = [0, *order]
    if back:
        path.append(len(order) + 1)
    return tuple(sum(matrix[i][j] for i, j in pairwise(path)) for matrix in (distances, durations))


def _legacy_order(distances, count):
    order = [1]
    remaining = list(range(2, count + 1))
    while remaining:
        order.append(min(remaining, key=distances[order[-1]].__getitem__))
        remaining.remove(order[-1])
    return order


def _fixture_roads(size):
    rng = Random(308)

    def matrix(limit):
        return [[rng.randint(1, limit) if j != i else 0 for j in range(size)] for i in range(size)]

    return matrix(20_000), matrix(1800)


@pytest.mark.parametrize("count", [1, 2, 10, 35, 50, 100])
@pytest.mark.parametrize("back", [False, True])
def test_whole_trip_planning_and_manual_estimate(count, back, monkeypatch, offline):
    size = count + 1 + int(back)
    points = [point(i) for i in range(size)]
    ids = {f"{p['lng']:.6f},27.000000": i for i, p in enumerate(points)}
    roads, seconds = _fixture_roads(size)
    calls = []

    def fake(api, **payload):
        assert api == "distance" and set(payload) == {"origins", "destination", "type"} and payload["type"] == 1
        target = ids[payload["destination"]]
        sources = [ids[coord] for coord in payload["origins"].split("|")]
        assert len(sources) == count and len(set(sources)) == count
        assert target not in sources and max(sources) <= count
        if target == count + 1:
            assert 0 not in sources
        calls.append(target)
        rows = [
            dict(origin_id=str(i), dest_id=1, distance=str(roads[source][target]), duration=seconds[source][target])
            for i, source in enumerate(sources, 1)
        ]
        return dict(status="1", info="OK", results=rows[::-1])

    monkeypatch.setattr(maps, "amap", fake)
    matrices = [[[None] * size for _ in range(size)] for _ in range(2)]
    for j in range(1, size):
        column = trip.matrix_column(points, j, back)
        assert column["dest"] == j
        for source in range(size):
            for m, field, truth in zip(matrices, ("distances", "durations"), (roads, seconds), strict=True):
                cell = column[field][source]
                if back and ((source == count + 1 and j != source) or (source == 0 and j == count + 1)):
                    assert cell is None
                else:
                    assert cell == truth[source][j]
                m[source][j] = cell
    original = deepcopy(matrices)
    plan = trip.plan_route(*matrices, back)
    assert sorted(plan["order"]) == list(range(1, count + 1))
    score = (plan["distance"], plan["duration"])
    assert score == _measure(plan["order"], roads, seconds, back)
    assert score <= _measure(_legacy_order(roads, count), roads, seconds, back)
    assert score <= _measure(list(range(1, count + 1)), roads, seconds, back)
    manual = list(reversed(plan["order"]))
    assert _measure(manual, *matrices, back) == _measure(manual, roads, seconds, back)
    assert matrices == original and calls == list(range(1, size))
    assert offline == pytest.approx([0.22] * (size - 2))


@pytest.mark.parametrize("back", [False, True])
def test_small_route_matches_exhaustive_asymmetric_search(back):
    distances, durations = _fixture_roads(8 + back)
    result = trip.plan_route(distances, durations, back)
    expected = min((_measure(path, distances, durations, back), path) for path in permutations(range(1, 8)))
    assert ((result["distance"], result["duration"]), tuple(result["order"])) == expected


def test_depot_leg_changes_first_customer_and_is_in_total():
    d = [[None, 10, 20, None], [None, 0, 30, 10], [None, 30, 0, 80], [None, None, None, 0]]
    short = [row[:3] for row in d[:3]]
    assert trip.plan_route(short, short) == {"order": [1, 2], "distance": 40, "duration": 40}
    assert trip.plan_route(d, d, True) == {"order": [2, 1], "distance": 60, "duration": 60}


def test_distance_first_and_seconds_break_ties():
    d = [[None, 10, 11], [None, 0, 40], [None, 40, 0]]
    t = [[None, 2000, 5], [None, 0, 5000], [None, 5, 0]]
    assert trip.plan_route(d, t)["order"] == [1, 2]
    d[0][2] = 10
    assert trip.plan_route(d, t) == {"order": [2, 1], "distance": 50, "duration": 10}


def test_identical_endpoints_are_known_zero_but_customers_cannot_overlap(monkeypatch):
    points = [point(1), point(1), point(2), point(2)]
    calls = []

    def fake(api, **params):
        calls.append(params)
        assert "|" not in params["origins"]
        return {"status": 1, "results": [dict(origin_id=1, dest_id=1, distance=62, duration=8)]}

    monkeypatch.setattr(maps, "amap", fake)
    assert trip.matrix_column(points, 1, True)["distances"] == [0, 0, 62, None]
    assert trip.matrix_column(points, 2, True)["durations"] == [8, 8, 0, None]
    assert trip.matrix_column(points, 3, True)["distances"] == [None, 62, 0, 0]
    d = [[None, 0, 62, None], [None, 0, 62, 62], [None, 62, 0, 0], [None, None, None, 0]]
    assert trip.plan_route(d, d, True)["distance"] == 62
    assert trip.matrix_column([point(1), point(1)], 1)["durations"] == [0, 0]
    with pytest.raises(DriverError, match="重合"):
        trip.matrix_column([point(0), point(1), {**point(1), "lng": 111.0010001}], 1)
    assert len(calls) == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"duration": None},
        {"duration": "NaN"},
        {"duration": 0},
        {"duration": True},
        {"duration": 1.1},
        {"duration": -2},
        {"duration": "1.0"},
        {"duration": "9999999999"},
        {"distance": 0},
        {"distance": -3},
        {"info": "unknown"},
        {"code": "1"},
        {"dest_id": 2},
        {"origin_id": 3},
        {"origin_id": 1},
    ],
)
def test_do_not_publish_partial_or_ambiguous_columns(monkeypatch, changes):
    item = dict(origin_id=1, dest_id=1, distance=100, duration="38")
    rows = [item, {**item, "origin_id": 2, **changes}]
    monkeypatch.setattr(maps, "amap", lambda *a, **kw: {"status": 1, "results": rows})
    with pytest.raises(DriverError):
        trip.matrix_column([point(0), point(1), point(2)], 2)


@pytest.mark.parametrize(
    "points,dest,back",
    [
        ([], 1, False),
        ([point(0), point(1)], 1, True),
        ([point(0), point(1)], 0, False),
        ([point(0), point(1)], 2, False),
        ([point(0), point(1)], True, False),
        ([point(0), point(1)], 1, "yes"),
        ([point(0), None], 1, False),
        ([point(i) for i in range(102)], 1, False),
    ],
)
def test_invalid_requests_fail_without_network(points, dest, back):
    with pytest.raises(DriverError):
        trip.matrix_column(points, dest, back)


@pytest.mark.parametrize("bad", [True, 2.2, None, "2", -1, 0, 2**32, {}, float("nan")])
def test_reject_bad_or_missing_legs_even_if_order_would_skip_them(bad):
    d, t = _fixture_roads(5)
    d[3][1] = bad
    with pytest.raises(DriverError):
        trip.plan_route(d, t)


def test_matrix_validation_blocks_unexplained_zero_and_missing_cells():
    d, t = _fixture_roads(4)
    d[2][1] = t[2][1] = 0
    with pytest.raises(DriverError):
        trip.plan_route(d, t)
    d, t = _fixture_roads(4)
    d[0][1] = t[0][1] = d[0][2] = t[0][2] = 0
    with pytest.raises(DriverError):
        trip.plan_route(d, t)
    for distances, durations in [(None, None), ([], []), (d, t[:-1]), (d, [None] * 4), (d, [r[:-1] for r in t])]:
        with pytest.raises(DriverError):
            trip.plan_route(distances, durations)


def test_request_queue_rejects_excess_work_without_network(monkeypatch):
    monkeypatch.setattr(trip, "_next_request", 101.5)
    with pytest.raises(DriverError, match="稍后重试"):
        trip.phone_origin(111, 27)
