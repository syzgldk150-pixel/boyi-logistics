"""Only addresses or coordinates leave the station. Never include phone, waybill, or driver."""

import json
import os
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from shared.driver_dispatch import DriverError, check, complete, lock_task


def amap(api, **params):
    key = os.getenv("AMAP_WEB_SERVICE_KEY")
    check(key, "尚未配置高德 Web 服务，当前仍为点位顺序")
    try:
        with urlopen(
            "https://restapi.amap.com/v3/" + api + "?" + urlencode(dict(params, key=key)), timeout=3
        ) as response:
            payload = json.load(response)
        check(payload.get("status") == "1", "高德暂时无法规划，请稍后再试")
        return payload
    except Exception:
        raise DriverError("高德查询失败，路线未变更") from None


def locate_pending(connection, projection):
    if not os.getenv("AMAP_WEB_SERVICE_KEY"):
        return
    with connection() as cur:
        cur.execute("SELECT tracking_number FROM driver_tasks WHERE geo_at>UTC_TIMESTAMP()-INTERVAL 1 DAY")
        seen = {r["tracking_number"] for r in cur.fetchall()}
        candidates = [
            r
            for r in projection(cur)
            if not r["lng"] and r["address"] != "地址待核" and not r["proof"] and r["no"] not in seen
        ][:10]
    for row in candidates:
        address = row["address"]
        try:
            points = amap("geocode/geo", address=address, city="邵阳市")["geocodes"]
            geo = None
            if (
                len(points) == 1
                and points[0].get("city") == "邵阳市"
                and points[0].get("level") in ("门牌号", "兴趣点", "小区", "建筑物", "园区", "村庄")
            ):
                lng, lat = map(float, points[0]["location"].split(","))
                if 109 < lng < 113 and 25 < lat < 29:
                    geo = json.dumps(dict(address=address, lng=lng, lat=lat))
        except (DriverError, ValueError, KeyError, TypeError):
            return
        with connection() as cur:
            task = lock_task(cur, row["no"])
            old = json.loads(task["location"] or "{}")
            if old.get("address") != address:
                cur.execute(
                    "UPDATE driver_tasks SET location=%s,geo_at=UTC_TIMESTAMP() WHERE tracking_number=%s",
                    (geo, row["no"]),
                )
        time.sleep(0.25)


def road_order(rows, data):
    ids = data.get("ids")
    check(isinstance(ids, list) and 2 <= len(ids) <= 10 and len(set(ids)) == len(ids), "道路排序支持 2 至 10 站")
    stops = {
        r["no"]: f"{r['lng']:.6f},{r['lat']:.6f}"
        for r in rows
        if r["owner"] == "me" and r["lng"] and r["lat"] and complete(r) and not r["proof"] and not r["issue"]
    }
    check(all(n in stops for n in ids), "请先核实所有站点的坐标")
    matrix = {}
    for dest in ids[1:]:
        sources = [x for x in ids if x != dest]
        result = amap("distance", origins="|".join(stops[x] for x in sources), destination=stops[dest], type=1)
        for line in result.get("results", []):
            index = int(line["origin_id"]) - 1
            check(
                0 <= index < len(sources) and not line.get("info") and int(line["distance"]) > 0,
                "有站点无法驾车到达，请核对",
            )
            matrix[sources[index], dest] = int(line["distance"])
        check(all((s, dest) in matrix for s in sources), "道路距离不完整")
        time.sleep(0.22)
    route = [ids[0]]
    rest = ids[1:]
    while rest:
        nxt = min(rest, key=lambda n: matrix[route[-1], n])
        route.append(nxt)
        rest.remove(nxt)
    return {"ids": route}
