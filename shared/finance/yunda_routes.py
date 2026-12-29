"""Serialize financial ownership by exact platform/account/waybill across books."""

from shared.finance.db import fetchall
from shared.finance.errors import FinanceValidationError


def chunks(values, size=500):
    for i in range(0, len(values), size):
        part = tuple(values[i:i + size])
        yield part, ",".join(["%s"] * len(part))


def routes(c, keys, *, lock=False, ensure=False):
    """READ COMMITTED does not lock a missing key. Materialise it before competing writes."""
    result = {}
    for part, marks in chunks(sorted(set(keys))):
        if ensure:
            c.executemany(
                "INSERT INTO finance_yunda_routes(source_key,route) VALUES(%s,%s) ON DUPLICATE KEY UPDATE route=route",
                [(key, "unverified") for key in part],
            )
        c.execute(f"SELECT source_key,route FROM finance_yunda_routes WHERE source_key IN ({marks})"
                  + (" FOR UPDATE" if lock or ensure else ""), part)
        result.update((r["source_key"], r["route"]) for r in fetchall(c))
    return result


def apply_routes(c, proposed, *, statement=False):
    """Only a new verified capture may clear a pending picker. Never downgrade a reserved ticket."""
    current = routes(c, proposed, ensure=True)
    resolved = {}
    for key, route in proposed.items():
        old = current[key]
        if statement and old != "unverified":
            resolved[key] = old
        elif old in ("xinxiang", "conflict") and route != "xinxiang":
            # A contradictory capture must also stop posting from an earlier statement.
            resolved[key] = "conflict"
        else:
            resolved[key] = route
    for route in sorted(set(resolved.values())):
        keys = sorted(k for k, v in resolved.items() if v == route and current[k] != v)
        for part, marks in chunks(keys):
            c.execute(f"UPDATE finance_yunda_routes SET route=%s WHERE source_key IN ({marks})", (route, *part))
    return resolved


def require_ordinary(c, keys, *, register=False):
    yunda = [k for k in keys if k.startswith("yunda:")]
    for key, route in routes(c, yunda, ensure=register).items():
        if route not in ("ordinary", "unverified"):
            reason = "已归入新湘对账" if route == "xinxiang" else "取件员归属待核实"
            raise FinanceValidationError(f"韵达运单 {key.rsplit(':', 1)[-1]} {reason}，请核对后再处理。")
