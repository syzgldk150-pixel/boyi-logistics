"""One trip uses [phone, customers..., optional depot]. No route or location is persisted here."""

from functools import cache
from itertools import pairwise
from threading import Lock
from time import monotonic, sleep

from shared import driver_maps
from shared.driver_dispatch import DriverError, check

MAX_STOPS = 100
_pace_lock = Lock()
_next_request = 0.0


def _pace():
    # Keep the old driving API cadence across concurrent trip requests in this process.
    global _next_request
    with _pace_lock:
        now = monotonic()
        wait = max(0, _next_request - now)
        check(wait < 1, "规划请求较多，请稍后重试")
        _next_request = now + wait + 0.22
    if wait:
        sleep(wait)


def _coordinate(lng, lat):
    check(
        type(lng) in (int, float) and 73 < lng < 136 and type(lat) in (int, float) and 3 < lat < 54,
        "请核实站点或手机定位坐标",
    )
    return f"{lng:.6f},{lat:.6f}"


def phone_origin(lng, lat):
    """Convert one Android GPS fix from WGS84 to AMap coordinates, never the depot or customers."""
    location = _coordinate(lng, lat)
    _pace()
    data = driver_maps.amap("assistant/coordinate/convert", locations=location, coordsys="gps")
    driver_maps.check_amap(data)
    text = data.get("locations")
    message = "无法核实手机定位，请重新定位"
    check(isinstance(text, str), message)
    try:
        x, y = map(float, text.split(","))
    except ValueError:
        raise DriverError(message) from None
    _coordinate(x, y)
    check(abs(x - lng) < 0.1 and abs(y - lat) < 0.1, message)
    return {"lng": round(x, 6), "lat": round(y, 6)}


def _count(items, return_to_station):
    check(isinstance(items, list) and type(return_to_station) is bool, "路线参数有误")
    count = len(items) - 1 - int(return_to_station)
    check(1 <= count <= MAX_STOPS, f"每趟可规划 1 至 {MAX_STOPS} 个收货站点")
    return count


def matrix_column(points, dest_index, return_to_station=False):
    """One driving request per destination. An unused edge is null, never a zero estimate."""
    count = _count(points, return_to_station)
    size = len(points)
    check(type(dest_index) is int and 1 <= dest_index < size, "目的站序号有误")
    check(all(isinstance(p, dict) for p in points), "站点坐标格式有误")
    coords = [_coordinate(p.get("lng"), p.get("lat")) for p in points]
    check(len(set(coords[1 : count + 1])) == count, "不同收货站点定位重合，请先核对")
    distances, durations = [None] * size, [None] * size
    distances[dest_index] = durations[dest_index] = 0
    target = coords[dest_index]
    origins = {}
    # No trip goes straight from phone to depot or leaves the depot after finishing.
    for index in range(0 if dest_index <= count else 1, count + 1):
        if coords[index] == target:
            distances[index] = durations[index] = 0
        else:
            origins.setdefault(coords[index], []).append(index)
    if origins:
        _pace()
        legs = driver_maps.driving_legs(list(origins), target, with_time=True)
        for indices, (distance, duration) in zip(origins.values(), legs, strict=True):
            for index in indices:
                distances[index], durations[index] = distance, duration
    return {"dest": dest_index, "distances": distances, "durations": durations}


def _costs(distances, durations, count):
    size = len(distances)
    check(
        isinstance(durations, list)
        and len(durations) == size
        and all(isinstance(row, list) and len(row) == size for row in distances + durations),
        "道路距离或时间不完整",
    )
    # For an open route the extra terminal is virtual. Its incoming edges have no travel cost.
    end = count + 1
    costs = [[None] * (end + 1) for _ in range(end + 1)]
    max_seconds = 0
    zero_start = zero_end = 0
    for i in range(size):
        if end == size:
            costs[i][end] = 0
        for j in range(size):
            distance, duration = distances[i][j], durations[i][j]
            unused = j == 0 or i == end or (i == 0 and j == end)
            if unused and distance is None and duration is None:
                continue
            check(
                type(distance) is int
                and 0 <= distance <= 2_147_483_647
                and type(duration) is int
                and 0 <= duration <= 2_147_483_647
                and (distance == 0) == (duration == 0),
                "请重新获取完整的道路距离和时间",
            )
            if i == j:
                check(distance == 0, "同一站点的距离应为零")
            elif not unused and not distance:
                check(i == 0 or j == end, "不同收货站点的距离不能为零")
                zero_start += i == 0
                zero_end += j == end
            max_seconds = max(max_seconds, duration)
    check(zero_start <= 1 and zero_end <= 1, "站点重合，请核对位置")
    # Encoding (metres, seconds) this way keeps one metre above any possible time tie-break.
    factor = max_seconds * end + 1
    for i in range(count + 1):
        for j in range(1, size):
            if i != j and (i or j != end):
                costs[i][j] = distances[i][j] * factor + durations[i][j]
    return costs


def _exact(cost, count):
    """Small asymmetric paths can be optimized exactly with subset dynamic programming."""

    @cache
    def visit(current, remaining):
        if not remaining:
            return cost[current][count + 1], ()
        choices = []
        for i, nxt in enumerate(remaining):
            score, suffix = visit(nxt, remaining[:i] + remaining[i + 1 :])
            choices.append((cost[current][nxt] + score, (nxt,) + suffix))
        return min(choices)

    _, order = visit(0, tuple(range(1, count + 1)))
    visit.cache_clear()
    return list(order)


def _seeds(cost, distances, count):
    customers = list(range(1, count + 1))
    end = count + 1
    yield [0, *customers, end]
    # Include both the previous fixed-first heuristic and a free choice from the phone.
    for first, metric in ((1, distances), (min(customers, key=cost[0].__getitem__), cost)):
        path = [0, first]
        remaining = [x for x in customers if x != first]
        while remaining:
            node = min(remaining, key=metric[path[-1]].__getitem__)
            path.append(node)
            remaining.remove(node)
        yield [*path, end]
    # Seed with the farthest stop, then insert each stop where the added directed cost is least.
    far, *rest = sorted(customers, key=cost[0].__getitem__, reverse=True)
    path = [0, far, end]
    for stop in rest:
        _, at = min((cost[a][stop] + cost[stop][b] - cost[a][b], i) for i, (a, b) in enumerate(pairwise(path), 1))
        path.insert(at, stop)
    yield path


def _improve(path, cost):
    """Bounded best-improvement search with relocation and directed 2-opt moves."""
    end = len(path) - 1
    for _ in range(32):
        best = 0
        move = None
        for i in range(1, end):
            before, node, after = path[i - 1 : i + 2]
            removal = cost[before][after] - cost[before][node] - cost[node][after]
            for j in range(end):
                if j == i or j == i - 1:
                    continue
                a, b = path[j], path[j + 1]
                change = removal + cost[a][node] + cost[node][b] - cost[a][b]
                if change < best:
                    best, move = change, ("move", i, j)
            # Unlike a symmetric tour, every internal edge changes cost on reversal.
            reverse = 0
            for j in range(i + 1, end):
                prev, last, nxt = path[j - 1], path[j], path[j + 1]
                reverse += cost[last][prev] - cost[prev][last]
                change = reverse + cost[before][last] + cost[node][nxt] - cost[before][node] - cost[last][nxt]
                if change < best:
                    best, move = change, ("reverse", i, j)
        if move is None:
            break
        kind, i, j = move
        if kind == "move":
            path.insert(j if i < j else j + 1, path.pop(i))
        else:
            path[i : j + 1] = reversed(path[i : j + 1])
    return path


def plan_route(distances, durations, return_to_station=False):
    """Pure in-memory planning. Matrix rows are sources, columns are destinations."""
    count = _count(distances, return_to_station)
    costs = _costs(distances, durations, count)
    if count <= 10:
        order = _exact(costs, count)
    else:
        seeds = dict.fromkeys(tuple(path) for path in _seeds(costs, distances, count))
        paths = (_improve(list(path), costs) for path in seeds)
        best = min(paths, key=lambda path: sum(costs[i][j] for i, j in pairwise(path)))
        order = best[1:-1]
    check(sorted(order) == list(range(1, count + 1)), "站点核对失败，请重新规划")
    path = [0, *order]
    if return_to_station:
        path.append(count + 1)
    return {
        "order": order,
        "distance": sum(distances[i][j] for i, j in pairwise(path)),
        "duration": sum(durations[i][j] for i, j in pairwise(path)),
    }
