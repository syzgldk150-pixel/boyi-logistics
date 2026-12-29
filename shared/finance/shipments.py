"""Import a complete native day. Never copy a platform fee into customer revenue."""

from __future__ import annotations

from datetime import datetime
import json

from shared.finance.business import PLATFORMS, audit, require
from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.errors import FinanceError
from shared.finance.models import parse_date
from shared.finance.rules.doc_rules import is_cancelled
from shared.finance.yunda_routes import apply_routes


def _source_row(source, account, day, row):
    require(isinstance(row, dict), "寄件记录不是有效对象。")
    number = row.get("waybill_no")
    require(
        isinstance(number, str) and number == number.strip() and 0 < len(number) <= 100 and ":" not in number,
        "原站返回的运单号缺失或不规范。",
    )
    data = dict(
        origin=source, channel=source, provider_account=account, open_date=day, own_no=number, downstream=number
    )
    for name in (
        "sender_name",
        "receiver_name",
        "receiver_phone",
        "destination_site",
        "goods_name_lines",
        "quantity_lines",
        "weight_volume",
        "status",
    ):
        value = row.get(name)
        require(value is None or isinstance(value, str), "原站寄件字段格式异常。")
        if value:
            data[name] = value
    data["customer"] = data.get("sender_name", "")[:160]
    if source == "yunda":
        route = row.get("finance_route")
        require(route in ("ordinary", "pending", "xinxiang"), "韵达取件员归属不完整，请重新拉取。")
        data["finance_route"] = route
    if source == "best":
        parcels = row.get("parcels")
        require(
            isinstance(parcels, list)
            and parcels
            and all(
                isinstance(p, dict)
                and isinstance(p.get("number"), str)
                and p["number"].startswith(number)
                and isinstance(p.get("status"), str)
                for p in parcels
            )
            and len({p["number"] for p in parcels}) == len(parcels)
            and str(len(parcels)) == data.get("quantity_lines"),
            "百世子单与主单或件数不一致。",
        )
        data["parcels"] = [{"number": p["number"], "status": p["status"]} for p in parcels]
    return f"{source}:{account}:{number}", data


def _verified_day(data, snapshot):
    source = data.get("source")
    account = data.get("account")
    day = parse_date(data.get("day"), "开单日期")
    require(
        source in PLATFORMS
        and isinstance(account, str)
        and account == account.strip()
        and 0 < len(account) <= 120
        and ":" not in account,
        "请选择平台业务账号。",
    )
    require(
        isinstance(snapshot, dict)
        and snapshot.get("complete") is True
        and snapshot.get("source") == source
        and snapshot.get("account") == account
        and snapshot.get("day") == day.isoformat(),
        "寄件范围或账号不一致。",
    )
    try:
        observed = datetime.fromisoformat(snapshot["captured_at"])
    except (KeyError, ValueError, TypeError):
        observed = None
    rows = snapshot.get("rows")
    require(
        observed
        and observed.tzinfo
        and type(snapshot.get("count")) is int
        and isinstance(rows, list)
        and len(rows) == snapshot["count"] <= 20000,
        "寄件清单没有完整读回，未导入。",
    )
    lookup = dict(_source_row(source, account, day, row) for row in rows)
    require(len(lookup) == len(rows), "同一平台账号和日期返回了重复单号，未导入。")
    return source, account, day, lookup


def _snapshot_key(item):
    if not item:
        return "missing"
    identity = [
        item.get(k) for k in ("own_no", "receiver_name", "receiver_phone", "destination_site", "quantity_lines")
    ]
    identity.extend((is_cancelled(item), sorted(p["number"] for p in item.get("parcels", []))))
    return request_sha256("shipping", "identity", identity)


def _compare(c, old, new, actor):
    """Report disappearing/cancelled/changed tickets. A normal logistics status update is harmless."""
    original = json.loads(old["raw_json"])
    key = _snapshot_key(new)
    expected = original.get("_acknowledged") or _snapshot_key(original)
    if expected == key:
        reason = ""
    elif new is None:
        reason = "本次原站清单未包含该票"
    elif is_cancelled(new):
        reason = "原站已作废"
    else:
        reason = "原站收件资料或件数已变化"
    if (not reason and not old["source_alert"]) or (
        reason and old["source_alert"] == reason and original.get("_change_key") == key
    ):
        return reason
    audit(c, old, actor, "source_change")
    if reason:
        original.update(_change_key=key, _new_snapshot=new)
    else:
        original.pop("_change_key", None)
        original.pop("_new_snapshot", None)
    c.execute(
        "UPDATE finance_business_orders SET source_alert=%s,raw_json=%s,revision=revision+1 WHERE id=%s AND book_id=%s",
        (reason, json_text(original), old["id"], c.book_id),
    )
    if old["merged_into"]:
        c.execute(
            "UPDATE finance_business_orders SET source_alert=%s,revision=revision+1 WHERE id=%s AND book_id=%s",
            (reason, old["merged_into"], c.book_id),
        )
    return reason


def acknowledge(c, row, actor, reason):
    require(row["source_alert"], "当前没有待核实的原站变更。")
    c.execute(
        "SELECT * FROM finance_business_orders WHERE book_id=%s AND merged_into=%s FOR UPDATE", (c.book_id, row["id"])
    )
    target = fetchone(c) or row
    raw = json.loads(target["raw_json"])
    require(raw.get("_change_key"), "原站变更记录不全，请刷新重拉。")
    audit(c, {**target, "check_reason": reason}, actor, "source_review")
    raw["_acknowledged"] = raw.pop("_change_key")
    raw.pop("_new_snapshot", None)
    c.execute("UPDATE finance_business_orders SET raw_json=%s WHERE id=%s", (json_text(raw), target["id"]))
    c.execute(
        "UPDATE finance_business_orders SET revision=revision+1,source_alert='' WHERE book_id=%s AND id IN (%s,%s)",
        (c.book_id, row["id"], target["id"]),
    )
    return {"id": row["id"]}


def _insert(c, day, actor, batch, source, account, rows):
    if not rows:
        return
    c.executemany(
        "INSERT INTO finance_business_orders(book_id,open_date,origin,own_no,channel,downstream,"
        "provider_account,customer,raw_json,created_by,capture_batch) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        [
            (
                c.book_id,
                day,
                source,
                r["own_no"],
                source,
                r["downstream"],
                account,
                r["customer"],
                json_text(r),
                actor.actor_id,
                batch,
            )
            for r in rows
        ],
    )
    c.execute("SELECT id,own_no FROM finance_business_orders WHERE book_id=%s AND capture_batch=%s", (c.book_id, batch))
    ids = {r["own_no"]: r["id"] for r in fetchall(c)}
    require(len(ids) == len(rows), "导入票数未核平。")
    c.executemany(
        "INSERT INTO finance_business_links(source_key,order_id,original) VALUES(%s,%s,%s)",
        [(f"{source}:{account}:" + r["own_no"], ids[r["own_no"]], json_text(r)) for r in rows],
    )


def _match(c, source, account, day, lookup):
    keys = sorted(lookup)
    existing = {}
    for offset in range(0, len(keys), 500):
        part = tuple(keys[offset : offset + 500])
        marks = ",".join(["%s"] * len(part))
        c.execute(f"SELECT source_key FROM finance_legacy_order_keys WHERE source_key IN ({marks})", part)
        existing.update({r["source_key"]: None for r in fetchall(c)})
        c.execute(
            f"SELECT l.source_key,o.id,o.book_id,o.open_date,o.dispatch_status FROM finance_business_links l "
            f"JOIN finance_business_orders o ON o.id=l.order_id WHERE l.source_key IN ({marks}) FOR UPDATE",
            part,
        )
        existing.update({r["source_key"]: r for r in fetchall(c)})
    c.execute(
        "SELECT * FROM finance_business_orders WHERE book_id=%s AND open_date=%s AND origin=%s "
        "AND provider_account=%s AND capture_batch IS NOT NULL AND dispatch_status<>'excluded' FOR UPDATE",
        (c.book_id, day, source, account),
    )
    local = {f"{source}:{account}:" + r["own_no"]: r for r in fetchall(c)}
    return existing, local


def _save(repo, c, data, snapshot, actor, batch, target):
    source, account, day, lookup = _verified_day(data, snapshot)
    start = repo._load_settings(c)["start_month"]
    require(not start or str(day)[:7] >= start, "开单早于账套启用月。")
    repo._lock_open_period(c, day.isoformat()[:7])
    c.execute(
        "SELECT result_json FROM finance_events WHERE target_type='shipping_day' AND target_id=%s "
        "ORDER BY created_at DESC,id DESC LIMIT 1",
        (target,),
    )
    last = fetchone(c)
    if last:
        stored = json.loads(last["result_json"])
        require(
            datetime.fromisoformat(stored["captured_at"]) <= datetime.fromisoformat(snapshot["captured_at"]),
            "已有更新的寄件快照，请刷新查看。",
        )
    ownership = {}
    if source == "yunda":
        ownership = apply_routes(c, {key: item["finance_route"] for key, item in lookup.items()})
    existing, local = _match(c, source, account, day, lookup)
    conflicts, fresh, alerts = [], [], []
    duplicates = cancelled = xinxiang = 0
    pending = []
    routed = set()
    for key, item in lookup.items():
        old = existing.get(key)
        route = ownership.get(key, "ordinary")
        if route != "ordinary":
            routed.add(key)
            if route in ("pending", "conflict"):
                reason = "取件员缺失或归属冲突，请核对普通寄件和填仓后重拉"
            elif key in existing and (not old or old["dispatch_status"] != "excluded"):
                reason = "新湘运单已有普通开单记录，请核对原单和凭证"
            else:
                xinxiang += 1
                continue
            pending.append({"number": item["own_no"], "reason": reason})
        elif key in existing and (not old or old["book_id"] != c.book_id or old["open_date"] != day):
            conflicts.append(item["own_no"])
        elif old:
            duplicates += 1
        elif is_cancelled(item):
            cancelled += 1
        else:
            fresh.append(item)
    changed = 0
    for key, old in local.items():
        if key in routed:
            continue  # 已读回，不能当作原站缺单或覆盖原单资料。
        reason = _compare(c, old, lookup.get(key), actor)
        if reason:
            changed += int(key in lookup)
            alerts.append({"number": old["own_no"], "reason": reason})
    _insert(c, day, actor, batch, source, account, fresh)
    duplicates -= changed
    require(
        duplicates >= 0 and duplicates + changed + len(conflicts) + cancelled + len(fresh) + xinxiang + len(pending) == len(lookup),
        "请复核归集数量。",
    )
    return {
        "source": source,
        "account": account,
        "day": str(day),
        "captured_at": snapshot["captured_at"],
        "total": len(lookup),
        "created": len(fresh),
        "duplicates": duplicates,
        "changed": changed,
        "cancelled": cancelled,
        "conflicts": conflicts,
        "alerts": alerts,
        "xinxiang": xinxiang,
        "pending": pending,
        "complete": not (conflicts or alerts or pending),
    }


class ShippingMixin:
    def check_shipping(self, data, *, actor, request_id):
        """Reject an inaccessible book before invoking a provider, and replay acknowledged writes."""
        with self._transaction(write=True) as c:
            if "day" not in data:
                return None
            target = request_sha256("shipping", "scope", data)
            c.execute("SELECT action,request_sha256,result_json FROM finance_events WHERE request_id=%s", (request_id,))
            saved = fetchone(c)
            if saved:
                digest = request_sha256("shipping.collect", f"{actor.actor_id}:shipping_day:{target}", data)
                if saved["action"] != "shipping.collect" or saved["request_sha256"] != digest:
                    raise FinanceError("REQUEST_ID_REUSED", "请求标识已被其他操作使用。")
                return json.loads(saved["result_json"])
            day = parse_date(data["day"], "开单日")
            start = self._load_settings(c)["start_month"]
            require(not start or str(day)[:7] >= start, "开单早于账套启用月。")
            require(not self._period_is_closed(c, str(day)[:7]), "已结账月份不可归集。")
        return None

    def collect_shipping(self, data, snapshot, *, actor, request_id):
        target = request_sha256("shipping", "scope", data)
        return self._write(
            request_id=request_id,
            action="shipping.collect",
            target_type="shipping_day",
            target_id=target,
            payload=data,
            actor=actor,
            work=lambda c: _save(self, c, data, snapshot, actor, request_id, target),
        )
