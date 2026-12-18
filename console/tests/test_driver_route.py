"""No external geocoding, credentials, or database. Exercise the same column protocol as the phone."""

from unittest.mock import Mock

import pytest

from console.services import driver_route as route
from shared.driver_dispatch import DriverError


def sample(count, returning=True):
    deliveries = [
        dict(
            no=f"R{i:011}",
            owner="me",
            total=2,
            arrived=2,
            version=4,
            proof=False,
            issue="",
            address=f"示例路 {i} 号",
            lng=111 + i / 1000,
            lat=27.3,
        )
        for i in range(1, count + 1)
    ]
    stops = [dict(lng=r["lng"], lat=r["lat"], orders=[dict(no=r["no"], version=r["version"])]) for r in deliveries]
    body = dict(
        stops=stops,
        origin=dict(lng=111.60, lat=27.1, coordsys="gps"),
        returnToStation=returning,
        station=dict(lng=111.72, lat=27.2) if returning else None,
    )
    return deliveries, body


@pytest.fixture
def cursor(monkeypatch):
    cur = Mock()
    cur.fetchone.return_value = dict(station_lng=111.72, station_lat=27.2, segment_capacity=6)
    monkeypatch.setattr(route.driver_maps, "amap", Mock(side_effect=AssertionError("Unexpected online service")))
    monkeypatch.setattr(route.driver_trip, "_pace", lambda: None)
    return cur


@pytest.mark.parametrize(("count", "returning"), [(1, False), (2, True), (35, False), (51, True), (100, True)])
def test_trip_reuses_origin_and_checks_again_before_plan_and_navigation(cursor, monkeypatch, count, returning):
    selected, body = sample(count, returning)
    projection = Mock(return_value=selected)
    convert = Mock(return_value=dict(lng=111.61, lat=27.11))
    monkeypatch.setattr(route, "rows", projection)
    monkeypatch.setattr(route.driver_trip, "phone_origin", convert)

    def legs(origins, destination, *, with_time):
        assert 1 <= len(origins) <= 100 and with_time
        assert all("R" not in p for p in origins + [destination])
        return [(120, 15)] * len(origins)

    driving = Mock(side_effect=legs)
    monkeypatch.setattr(route.driver_maps, "driving_legs", driving)
    n = count + 1 + int(returning)
    distances = [[None] * n for _ in range(n)]
    durations = [[None] * n for _ in range(n)]
    for j in range(1, n):
        job = route.prepare_route(cursor, 33, dict(body, step="column", dest=j))
        assert driving.call_count == j - 1  # nothing runs inside the transaction
        column = job()
        assert column["dest"] == j
        body["ticket"] = column["ticket"]
        for i in range(n):
            distances[i][j], durations[i][j] = column["distances"][i], column["durations"][i]
    assert projection.call_count == 1
    assert driving.call_count == n - 1
    convert.assert_called_once_with(111.60, 27.1)
    plan = dict(body, step="plan", distances=distances, durations=durations)
    answer = route.prepare_route(cursor, 33, plan)()
    assert sorted(answer["order"]) == list(range(1, count + 1))
    assert (answer["distance"], answer["duration"]) == (120 * (n - 1), 15 * (n - 1))
    assert route.prepare_route(cursor, 33, dict(body, step="check"))()["ok"]
    assert projection.call_count == 3
    assert driving.call_count == n - 1
    selected[0]["version"] += 1
    for request in (plan, dict(body, step="check")):
        with pytest.raises(DriverError) as err:
            route.prepare_route(cursor, 33, request)
        assert err.value.code == "ROUTE_CHANGED"


@pytest.mark.parametrize(
    "change",
    [
        dict(proof=True),
        dict(signed=True),
        dict(hasProof=True),
        dict(proofState="retake"),
        dict(retakeReason="模糊"),
        dict(owner=""),
        dict(issue="改天送"),
        dict(version=5),
        dict(arrived=1),
        dict(address="地址待核"),
        dict(lng=None),
        dict(lng=111.9),
        dict(lng=None, lat=None),
    ],
)
def test_block_ineligible_stops(cursor, monkeypatch, change):
    selected, body = sample(1)
    selected[0].update(change)
    monkeypatch.setattr(route, "rows", Mock(return_value=selected))
    with pytest.raises(DriverError) as err:
        route.prepare_route(cursor, 33, dict(body, step="column", dest=1))
    assert err.value.code == "ROUTE_CHANGED"


def test_merge_only_same_address_unambiguous_and_at_least_one_located(cursor, monkeypatch):
    selected, body = sample(2)
    monkeypatch.setattr(route, "rows", Mock(return_value=selected))
    first, second = body["stops"]
    first["orders"] += second["orders"]
    body.update(step="check", stops=[first])
    selected[1].update(lng=None, lat=None)
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 1, body)
    selected[1]["address"] = "示例路  1 号 "
    assert route.prepare_route(cursor, 1, body)()["ok"]
    selected[1].update(lng=111.4, lat=27.3)
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 1, body)
    first["orders"].append(first["orders"][0])
    with pytest.raises(DriverError, match="重复"):
        route.prepare_route(cursor, 1, body)


def test_ticket_is_temporary_bound_to_driver_version_and_location(cursor, monkeypatch):
    selected, body = sample(2)
    body.update(step="column", dest=1)
    projection = Mock(return_value=selected)
    monkeypatch.setattr(route, "rows", projection)
    monkeypatch.setattr(route.driver_trip, "phone_origin", Mock(return_value=dict(lng=111.61, lat=27.11)))
    monkeypatch.setattr(route.driver_trip, "matrix_column", Mock(return_value={}))
    monkeypatch.setattr(route, "time", Mock(time=Mock(return_value=1)))
    body["ticket"] = route.prepare_route(cursor, 1, body)()["ticket"]
    projection.return_value = []
    route.prepare_route(cursor, 1, dict(body, dest=2))
    assert projection.call_count == 1
    for did, request in [
        (2, body),
        (1, dict(body, ticket=body["ticket"] + "0")),
        (1, dict(body, stops=body["stops"][:1])),
        (1, dict(body, origin={**body["origin"], "lng": 111.62})),
    ]:
        with pytest.raises(DriverError):
            route.prepare_route(cursor, did, request)
    route.time.time.return_value = 182
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 1, body)


def test_invalid_depot_trip_size_gps_and_legacy(cursor, monkeypatch):
    selected, body = sample(1)
    monkeypatch.setattr(route, "rows", Mock(return_value=selected))
    for bad in (
        dict(station=None),
        dict(station=dict(lng=111.70, lat=27.20)),
        dict(origin=dict(lng=111.61, lat=27.1, coordsys="gcj02")),
        dict(returnToStation=1),
        dict(dest=0),
        dict(stops=[]),
        dict(stops=sample(101)[1]["stops"]),
        dict(step="plan", distances=[[0]]),
    ):
        with pytest.raises(DriverError):
            route.prepare_route(cursor, 2, {**body, "step": "column", "dest": 1, **bad})
    legacy = Mock(return_value={"ids": ["X", "Y"]})
    monkeypatch.setattr(route.driver_maps, "road_order", legacy)
    job = route.prepare_route(cursor, 1, {"ids": ["X", "Y"]})
    legacy.assert_not_called()
    assert job() == {"ids": ["X", "Y"]}
    legacy.assert_called_once_with(selected, {"ids": ["X", "Y"]})
