"""Only addresses or coordinates leave the station. Never include phone, waybill, or driver."""

import json
import math
import os
import re
import time
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from shared.driver_dispatch import DriverError, check, ready_to_deliver, current, rows


def amap(api, **params):
    key = os.getenv("AMAP_WEB_SERVICE_KEY")
    check(key, "尚未配置高德 Web 服务，当前仍为点位顺序")
    try:
        with urlopen(
            "https://restapi.amap.com/v3/" + api + "?" + urlencode(dict(params, key=key)), timeout=3
        ) as response:
            return json.load(response)
    except Exception as exc:
        # Permit one bounded retry only for a transient read failure. Never forward an API URL.
        transient = isinstance(exc, (TimeoutError, ConnectionError)) or (
            isinstance(exc, URLError) and isinstance(exc.reason, (TimeoutError, ConnectionError))
        )
        if isinstance(exc, HTTPError):
            transient = exc.code in (502, 503, 504)
        code = "ROUTE_TRANSIENT" if transient and api in ("distance", "assistant/coordinate/convert") else "CONFLICT"
        raise DriverError("高德查询失败，路线未变更", code=code) from None


def check_amap(data):
    check(
        isinstance(data, dict)
        and str(data.get("status")) == "1"
        # AMap returns "ok" for GPS conversion and "OK" for driving distances.
        and data.get("info", "OK") in ("OK", "ok")
        and str(data.get("infocode", "10000")) == "10000",
        "高德返回异常，请稍后再试",
    )


def _results(data, field):
    check_amap(data)
    check(
        isinstance(data.get(field), list) and ("count" not in data or str(data["count"]) == str(len(data[field]))),
        "高德返回异常，请稍后再试",
    )
    return data[field]


def _awaiting_delivery(row):
    return not (
        row["proof"]
        or row.get("dispatchable") is False
        or row.get("signed")
        or row.get("hasProof")
        or row.get("later")
        or row.get("handover")
        or row.get("retakeReason")
        or row.get("proofState") == "retake"
    )


def _unlocated(row):
    return (
        row["lng"] is None
        and row["lat"] is None
        and row["address"]
        and row["address"] != "地址待核"
        and _awaiting_delivery(row)
    )


def _candidates(cur, projection):
    cur.execute("""SELECT tracking_number,location,geo_at,geo_at>UTC_TIMESTAMP()-INTERVAL 10 MINUTE AS cooling
                   FROM driver_tasks WHERE geo_at>UTC_TIMESTAMP()-INTERVAL 1 DAY""")
    recent = {r["tracking_number"]: r for r in cur.fetchall()}
    fresh, retries = [], []
    for row in projection(cur):
        if not _unlocated(row):
            continue
        task = recent.get(row["no"])
        old = json.loads(task["location"] or "{}") if task else {}
        if old.get("address") != row["address"] or old.get("version") != row["version"]:
            fresh.append(row.copy())
        elif old.get("retry") and not task["cooling"]:
            retries.append(row.copy())
    # An outage or repeatedly malformed address must not consume every subsequent batch.
    retries.sort(key=lambda r: recent[r["no"]]["geo_at"])
    return (fresh + retries)[:10]


def _locate(address):
    points = _results(amap("geocode/geo", address=address, city="邵阳市"), "geocodes")
    if len(points) != 1:
        return {}
    point = points[0]
    check(isinstance(point, dict))
    if point.get("city") != "邵阳市" or point.get("level") not in (
        "门牌号",
        "兴趣点",
        "小区",
        "建筑物",
        "园区",
        "村庄",
    ):
        return {}
    check(isinstance(point.get("location"), str))
    lng, lat = map(float, point["location"].split(","))
    check(math.isfinite(lng) and math.isfinite(lat))
    if 109 < lng < 113 and 25 < lat < 29:
        return {"lng": lng, "lat": lat}
    return {}


def _lookup(address):
    try:
        return _locate(address)
    except ValueError:  # Includes DriverError from the API and malformed coordinate strings.
        return {"retry": True}
    finally:
        time.sleep(0.25)


def locate_pending(connection, projection):
    if not os.getenv("AMAP_WEB_SERVICE_KEY"):
        return
    with connection() as cur:
        candidates = _candidates(cur, projection)
    for row in candidates:
        address, no, revision = row["address"], row["no"], row["version"]
        geo = dict(address=address, version=revision, **_lookup(address))
        try:
            with connection() as cur:
                live = current(cur, no, revision)
                if not _unlocated(live) or live["address"] != address or live["driverId"] != row["driverId"]:
                    continue
                cur.execute(
                    """UPDATE driver_tasks SET location=%s,geo_at=UTC_TIMESTAMP()
                       WHERE tracking_number=%s AND revision=%s AND proof_id IS NULL""",
                    (json.dumps(geo), no, revision),
                )
        except DriverError:
            # An assignment change or an order leaving the station invalidates this lookup only.
            continue


# The Console is threaded. Serialize only supplemental geocoding, across drivers,
# so the next caller sees the first caller's committed results and shares its QPS.
_pool_geocoder = Lock()


def _pool_rows(cur, did, versions):
    selected = rows(cur, did, numbers=list(versions))
    result = {r["no"]: r for r in selected}
    if (
        len(selected) != len(versions)
        or result.keys() != versions.keys()
        or any(
            r["owner"] or r["version"] != versions[r["no"]] or not _awaiting_delivery(r) or r["issue"] for r in selected
        )
    ):
        raise DriverError("待派运单已变化，请同步后重新规划", code="ROUTE_CHANGED")
    return result


def _pool_points(cur, addresses):
    # Only reuse driver-triggered geocodes, never office pins or a previous
    # automatic failure. The first driver gets one fresh try in the latter case.
    cur.execute("""SELECT tracking_number,location,geo_at FROM driver_tasks
                   WHERE geo_at>UTC_TIMESTAMP()-INTERVAL 10 MINUTE AND driver_id IS NULL AND proof_id IS NULL
                     AND location->>'$.pool'='true' AND location->'$.version'=revision ORDER BY geo_at DESC""")
    points, cached = {}, set()
    for item in cur.fetchall():
        geo = json.loads(item["location"])
        key = " ".join(geo["address"].split())
        if key not in addresses:
            continue
        cached.add((item["tracking_number"], key))
        if key not in points:
            points[key] = ({k: geo[k] for k in ("lng", "lat", "retry") if k in geo}, item["geo_at"])
    return points, cached


def _pool_batch(connection, did, versions):
    with connection() as cur:
        original = _pool_rows(cur, did, versions)
        missing = {no: " ".join(r["address"].split()) for no, r in original.items() if _unlocated(r)}
        points, cached = _pool_points(cur, set(missing.values())) if missing else ({}, set())
    # Neither the driver session nor any task row stays locked during a network call.
    for address in dict.fromkeys(missing.values()):
        if address not in points:
            points[address] = _lookup(address), None

    live = original
    writes = [(no, key) for no, key in missing.items() if (no, key) not in cached]
    if writes:
        with connection() as cur:
            # Use the same lock order as claims. Lock before the first snapshot read.
            cur.executemany(
                """INSERT INTO driver_tasks (tracking_number) VALUES (%s)
                   ON DUPLICATE KEY UPDATE tracking_number=tracking_number""",
                [(no,) for no in sorted(missing)],
            )
            live = _pool_rows(cur, did, versions)
            if any(r["address"] != original[no]["address"] for no, r in live.items()):
                raise DriverError("待派地址已变化，请同步后重新规划", code="ROUTE_CHANGED")
            for no, key in writes:
                row = live[no]
                if not _unlocated(row):  # A manual correction or the scheduled worker won the race.
                    continue
                point, stamp = points[key]
                geo = dict(address=row["address"], version=row["version"], pool=True, **point)
                cur.execute(
                    """UPDATE driver_tasks SET location=%s,geo_at=COALESCE(%s,UTC_TIMESTAMP())
                       WHERE tracking_number=%s AND revision=%s AND proof_id IS NULL AND driver_id IS NULL""",
                    (json.dumps(geo), stamp, no, row["version"]),
                )
    located = failed = 0
    for no, row in live.items():
        point = points[missing[no]][0] if no in missing and _unlocated(row) else row
        if point.get("lng") is not None and point.get("lat") is not None:
            located += 1
        elif point.get("retry"):
            failed += 1
    return {"located": located, "unresolved": len(versions) - located - failed, "failed": failed}


def locate_pool(connection, did, orders):
    """Resolve at most eight current public tickets. Call only after device authentication."""
    check(type(did) is int and did > 0, "请重新登录")
    check(isinstance(orders, list) and 1 <= len(orders) <= 8, "每次可定位 1 至 8 票")
    versions = {}
    for item in orders:
        check(
            isinstance(item, dict)
            and item.keys() == {"no", "version"}
            and isinstance(item["no"], str)
            and re.fullmatch(r"[A-Z0-9-]{5,40}", item["no"])
            and type(item["version"]) is int
            and item["version"] > 0,
            "请核对待派单号和版本",
        )
        check(item["no"] not in versions, "同一票不能重复选择")
        versions[item["no"]] = item["version"]
    check(_pool_geocoder.acquire(timeout=6), "正在为其他司机定位，请稍后重试")
    try:
        return _pool_batch(connection, did, versions)
    finally:
        _pool_geocoder.release()


def _positive(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
        value = int(value)
    check(type(value) is int and 0 < value <= 2_147_483_647, "道路距离数据异常，请核对")
    return value


def driving_legs(origins, destination, *, with_time):
    """Restore API origin order. The legacy distance-only client doesn't need durations."""
    check(1 <= len(origins) <= 100, "高德单次支持 1 至 100 个起点")
    result = amap("distance", origins="|".join(origins), destination=destination, type=1)
    lines = _results(result, "results")
    check(len(lines) == len(origins), "道路距离不完整")
    legs = [None] * len(origins)
    for line in lines:
        check(isinstance(line, dict) and "info" not in line and "code" not in line, "有站点无法驾车到达，请核对")
        index = _positive(line.get("origin_id")) - 1
        check(_positive(line.get("dest_id")) == 1 and index < len(origins), "道路距离与站点不符")
        check(legs[index] is None, "道路距离包含重复站点")
        legs[index] = (_positive(line.get("distance")), _positive(line.get("duration")) if with_time else None)
    return legs


def road_order(rows, data):
    ids = data.get("ids") if isinstance(data, dict) else None
    check(
        isinstance(ids, list)
        and 2 <= len(ids) <= 10
        and all(isinstance(n, str) and n.strip() for n in ids)
        and len(set(ids)) == len(ids),
        "道路排序支持 2 至 10 站",
    )
    stops = {}
    for row in rows:
        no = row["no"]
        if no not in ids:
            continue
        lng, lat = row["lng"], row["lat"]
        check(
            no not in stops
            and row["owner"] == "me"
            and ready_to_deliver(row)
            and _awaiting_delivery(row)
            and not row["issue"]
            and type(lng) in (int, float)
            and 73 < lng < 136
            and type(lat) in (int, float)
            and 3 < lat < 54,
            "请先核实所有站点的坐标和派送状态",
        )
        stops[no] = f"{lng:.6f},{lat:.6f}"
    check(len(set(stops.values())) == len(ids), "站点坐标缺失或重合，请先核实")
    matrix = {}
    for dest in ids[1:]:
        sources = [x for x in ids if x != dest]
        legs = driving_legs([stops[x] for x in sources], stops[dest], with_time=False)
        for source, (distance, _) in zip(sources, legs, strict=True):
            matrix[source, dest] = distance
        time.sleep(0.22)
    route = [ids[0]]
    rest = ids[1:]
    while rest:
        nxt = min(rest, key=lambda n: matrix[route[-1], n])
        route.append(nxt)
        rest.remove(nxt)
    return {"ids": route}
