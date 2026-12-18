"""Validate a driver's selected deliveries in a short transaction. Run AMap only after it closes."""

from functools import partial
import hmac
import json
import secrets
import time

from shared import driver_maps, driver_trip
from shared.driver_dispatch import DriverError, check, complete, rows

# Short-lived, per-process attestation for subsequent columns only. Never persist a GPS fix.
_TICKET_KEY = secrets.token_bytes(32)
_TICKET_SECONDS = 180


def _point(value):
    check(isinstance(value, dict), "请核实高德经纬度")
    lng, lat = value.get("lng"), value.get("lat")
    check(
        type(lng) in (int, float) and 73 < lng < 136 and type(lat) in (int, float) and 3 < lat < 54,
        "请核实经纬度，经度在前、纬度在后",
    )
    return {"lng": lng, "lat": lat}


def _capacity(value):
    check(type(value) is int and 1 <= value <= 50, "每段导航点数应为 1 至 50 的整数")
    return value


def route_settings(cur):
    cur.execute("SELECT station_lng,station_lat,segment_capacity FROM driver_route_settings WHERE id=1")
    row = cur.fetchone()
    check(row, "导航设置缺失，请联系管理员")
    lng, lat = row["station_lng"], row["station_lat"]
    check((lng is None) == (lat is None), "回站经纬度不完整，请联系管理员")
    station = None if lng is None else _point(dict(lng=float(lng), lat=float(lat)))
    return {"station": station, "capacity": _capacity(row["segment_capacity"])}


def save_route_settings(cur, config):
    check(isinstance(config, dict) and "station" in config, "请核对回站设置")
    station = config["station"]
    if station is not None:
        station = _point(station)
        check(all(round(v, 7) == v for v in station.values()), "回站经纬度最多保留七位小数")
    cur.execute(
        "UPDATE driver_route_settings SET station_lng=%s,station_lat=%s,segment_capacity=%s WHERE id=1",
        (station and station["lng"], station and station["lat"], _capacity(config.get("capacity"))),
    )
    check(route_settings(cur) == config, "导航设置保存失败，请刷新后核对")


def _current(valid):
    if not valid:
        raise DriverError("派送状态、地址或位置已变化，请同步后重新规划", code="ROUTE_CHANGED")


def _validate_orders(cur, did, stops):
    orders = {}
    for stop in stops:
        items = stop.get("orders")
        check(isinstance(items, list) and items, "每个站点都需要选择运单")
        for item in items:
            check(isinstance(item, dict), "请核对所选运单")
            no, version = item.get("no"), item.get("version")
            check(
                isinstance(no, str) and 0 < len(no) <= 40 and type(version) is int and version > 0, "请核对运单和版本"
            )
            check(no not in orders, "请勿重复选择同一票货物")
            orders[no] = version
    if not orders:
        return
    selected = rows(cur, did, numbers=list(orders))
    by_no = {row["no"]: row for row in selected}
    _current(len(selected) == len(orders) and by_no.keys() == orders.keys())
    seen = set()
    for stop in stops:
        addresses = set()
        located = False
        for item in stop["orders"]:
            row = by_no[item["no"]]
            _current(
                row["owner"] == "me"
                and row["version"] == item["version"]
                and complete(row)
                and driver_maps._awaiting_delivery(row)
                and not row["issue"]
            )
            address = " ".join(row["address"].split())
            _current(address and address != "地址待核")
            addresses.add(address)
            if row["lng"] is not None or row["lat"] is not None:
                _current(row["lng"] == stop["lng"] and row["lat"] == stop["lat"])
                located = True
        _current(located and len(addresses) == 1 and not addresses.intersection(seen))
        seen.update(addresses)


def _sign(context, payload):
    return hmac.digest(_TICKET_KEY, context + payload.encode(), "sha256").hex()


def _resume(context, ticket):
    if not isinstance(ticket, str) or len(ticket) > 160 or not ticket.isascii():
        return None
    payload, _, signature = ticket.rpartition(":")
    if not hmac.compare_digest(signature, _sign(context, payload)):
        return None
    expires, lng, lat = payload.split(":")
    if int(expires) <= time.time():
        return None
    return {"lng": float(lng), "lat": float(lat)}


def _column(context, ticket, origin, converted, points, dest, returning):
    if converted is None:
        converted = driver_trip.phone_origin(origin["lng"], origin["lat"])
        payload = f"{int(time.time()) + _TICKET_SECONDS}:{converted['lng']}:{converted['lat']}"
        ticket = payload + ":" + _sign(context, payload)
    column = driver_trip.matrix_column([converted, *points], dest, returning)
    return {**column, "ticket": ticket}


def prepare_route(cur, did, data):
    """Return a callable that captures neither a cursor nor a database connection."""
    check(isinstance(data, dict), "路线参数有误")
    if "step" not in data:
        return partial(driver_maps.road_order, rows(cur, did), data)
    step, stops, returning = data["step"], data.get("stops"), data.get("returnToStation")
    check(step in ("column", "plan", "check") and type(returning) is bool, "路线参数有误")
    check(isinstance(stops, list) and (stops or (step == "check" and returning)), "请先选择派送站点")
    check(len(stops) <= driver_trip.MAX_STOPS, f"每趟最多 {driver_trip.MAX_STOPS} 个收货站点")
    points = [_point(stop) for stop in stops]
    check(
        len({(round(p["lng"], 6), round(p["lat"], 6)) for p in points}) == len(points), "不同收货站点定位重合，请先核对"
    )
    config = route_settings(cur)
    if returning:
        check(config["station"], "尚未设置回站入口，请联系办公室")
        _current(_point(data.get("station")) == config["station"])
        points.append(config["station"])
    if step == "column":
        dest = data.get("dest")
        check(type(dest) is int and 1 <= dest <= len(points), "目的站序号有误")
        origin = _point(data.get("origin"))
        check(data["origin"].get("coordsys") == "gps", "请使用手机当前 GPS 定位")
        # Reusing a ticket never authorizes a plan or navigation. Both re-read all selected orders.
        context = json.dumps([did, stops, origin, returning, config], sort_keys=True, separators=(",", ":")).encode()
        ticket = data.get("ticket")
        converted = _resume(context, ticket)
        if converted is None:
            _validate_orders(cur, did, stops)
        return partial(_column, context, ticket, origin, converted, points, dest, returning)
    _validate_orders(cur, did, stops)
    if step == "check":
        return partial(dict, ok=True, routeSettings=config)
    distances, durations = data.get("distances"), data.get("durations")
    check(isinstance(distances, list) and len(distances) == len(points) + 1, "道路距离与站点数量不符")
    return partial(driver_trip.plan_route, distances, durations, returning)
