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
        dict(later=True),
        dict(handover="delivered"),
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


def pool_sample(count=2):
    selected, body = sample(count, returning=False)
    for stop, row in zip(body["stops"], selected, strict=True):
        row["owner"] = ""
        stop["address"] = row["address"]
    return selected, dict(body, scope="pool", step="column", dest=1)


def test_pool_routes_partial_arrivals_and_rechecks_all_public_bills_before_sorting(cursor, monkeypatch):
    selected, body = pool_sample()
    first = selected[0]
    first.update(arrived=1)
    other = dict(first, no="R00000000999", address=" 示例路  1 号 ", lng=None, lat=None)
    selected.extend([other, dict(first, no="R00000000888", owner="me")])
    body["stops"][0]["orders"].append(dict(no=other["no"], version=other["version"]))
    projection = Mock(return_value=selected)
    monkeypatch.setattr(route, "rows", projection)
    convert = Mock(return_value=dict(lng=111.61, lat=27.11))
    monkeypatch.setattr(route.driver_trip, "phone_origin", convert)
    driving = Mock(side_effect=[[(800, 90), (50, 10)], [(100, 10), (90, 12)]])
    monkeypatch.setattr(route.driver_maps, "driving_legs", driving)
    job = route.prepare_route(cursor, 33, body)
    convert.assert_not_called()
    driving.assert_not_called()
    a = job()
    body["ticket"] = a["ticket"]
    b = route.prepare_route(cursor, 33, dict(body, dest=2))()
    projection.assert_called_once_with(cursor, 33)
    convert.assert_called_once_with(111.60, 27.1)
    plan = dict(body, step="plan")
    for key in ("distances", "durations"):
        plan[key] = [[None, u, v] for u, v in zip(a[key], b[key], strict=True)]
    assert route.prepare_route(cursor, 33, plan)() == {"order": [2, 1], "distance": 150, "duration": 20}
    assert projection.call_count == 2
    first["owner"] = "me"
    with pytest.raises(DriverError) as err:
        route.prepare_route(cursor, 33, plan)
    assert err.value.code == "ROUTE_CHANGED"


@pytest.mark.parametrize(
    "change",
    [
        dict(owner="me"),
        dict(owner="another"),
        dict(version=5),
        dict(signed=True),
        dict(proof=True),
        dict(hasProof=True),
        dict(proofState="retake"),
        dict(later=True),
        dict(handover="delivered"),
        dict(retakeReason="模糊"),
        dict(issue="暂停"),
        dict(address="另一条路"),
        dict(lng=110.50),
        dict(lng=None, lat=None),
    ],
)
def test_pool_rejects_changed_or_unavailable_bill(cursor, monkeypatch, change):
    selected, body = pool_sample()
    selected[0].update(change)
    monkeypatch.setattr(route, "rows", Mock(return_value=selected))
    with pytest.raises(DriverError) as err:
        route.prepare_route(cursor, 33, body)
    assert err.value.code == "ROUTE_CHANGED"


def test_pool_rejects_conflicting_or_omitted_bills_and_split_addresses(cursor, monkeypatch):
    selected, body = pool_sample()
    monkeypatch.setattr(route, "rows", Mock(return_value=selected))
    first, second = body["stops"]
    selected[1]["address"] = second["address"] = first["address"]
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 33, body)
    body["stops"] = [first]
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 33, body)
    first["orders"].extend(second["orders"])
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 33, body)


def test_pool_scope_and_navigation_are_separate(cursor, monkeypatch):
    selected, body = pool_sample()
    projection = Mock(return_value=selected)
    monkeypatch.setattr(route, "rows", projection)
    for bad in (
        dict(scope="pool", ids=["X", "Y"]),
        dict(body, step="check"),
        dict(body, scope="unknown"),
        dict(body, scope=None),
        dict(body, returnToStation=True),
        dict(body, station=dict(lng=111.5, lat=27.5)),
        dict(body, stops=[dict(body["stops"][0], address=None)]),
        dict(body, stops=[dict(body["stops"][0], address="地址待核")]),
    ):
        with pytest.raises(DriverError):
            route.prepare_route(cursor, 33, bad)
    projection.assert_not_called()
    monkeypatch.setattr(route.driver_trip, "phone_origin", Mock(return_value=dict(lng=111.61, lat=27.11)))
    monkeypatch.setattr(route.driver_trip, "matrix_column", Mock(return_value={}))
    owned = {k: v for k, v in body.items() if k != "scope"}
    pool_ticket = route.prepare_route(cursor, 33, body)()["ticket"]
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 33, dict(owned, ticket=pool_ticket))
    for row in selected:
        row["owner"] = "me"
    owned_ticket = route.prepare_route(cursor, 33, owned)()["ticket"]
    with pytest.raises(DriverError):
        route.prepare_route(cursor, 33, dict(body, ticket=owned_ticket))


@pytest.mark.parametrize(("lng", "new_pin"), [(111.5, 111.5000004), (111.007813, 111.0078125)])
def test_pool_rechecks_omitted_address_pin_after_columns(cursor, monkeypatch, lng, new_pin):
    selected, body = pool_sample()
    first, other = selected
    body["stops"] = body["stops"][:1]
    first["lng"] = body["stops"][0]["lng"] = lng
    other.update(lng=None, lat=None)
    monkeypatch.setattr(route, "rows", Mock(return_value=selected))
    monkeypatch.setattr(route.driver_trip, "phone_origin", Mock(return_value=dict(lng=111.61, lat=27.11)))
    monkeypatch.setattr(route.driver_trip, "matrix_column", Mock(return_value={}))
    ticket = route.prepare_route(cursor, 33, body)()["ticket"]
    plan = dict(body, step="plan", ticket=ticket, distances=[[0, 200], [None, 0]], durations=[[0, 60], [None, 0]])
    other.update(lng=new_pin, lat=first["lat"])
    for request in (plan, body):
        with pytest.raises(DriverError) as err:
            route.prepare_route(cursor, 33, request)
        assert err.value.code == "ROUTE_CHANGED"
    other["owner"] = "me"
    assert route.prepare_route(cursor, 33, plan)()["order"] == [1]
    other["owner"] = ""
    selected.append(dict(other, no="R00000000999", lng=111.7))
    assert route.prepare_route(cursor, 33, plan)()["order"] == [1]
