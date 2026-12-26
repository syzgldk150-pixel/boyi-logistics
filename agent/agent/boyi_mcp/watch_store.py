"""Store only evidence digests and one-way transitions, never a replayable work queue."""
from __future__ import annotations

import json

from pymysql.err import IntegrityError

from agent import driver_worker
from agent.boyi_mcp import ToolProblem
from shared.automation_project_authorization import canonical_sha256


def owner(grant):
    return canonical_sha256([grant.client_id, grant.person_id, grant.account_id])


def _array(raw):
    values = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    if not isinstance(values, list) or any(not isinstance(s, str) or not s for s in values):
        raise ToolProblem("开单前的复核记录不完整。")
    return tuple(values)


def _load(cursor, subject, order_id, platform, *, lock=False):
    cursor.execute("""SELECT w.*, (SELECT o.reason FROM mcp_transport_observations o
                      WHERE o.owner_hash=w.owner_hash AND o.order_id=w.order_id AND o.revision=w.revision) AS reason
                      FROM mcp_transport_watches w WHERE w.owner_hash=%s AND w.order_id=%s AND w.platform=%s"""
                   + (" FOR UPDATE" if lock else ""), (subject, order_id, platform))
    row = cursor.fetchone()
    if row:
        row["before"] = _array(row.pop("before_json"))
        row["fields"] = _array(row.pop("fields_json"))
    return row


def _event(cursor, row, reason):
    cursor.execute("""INSERT INTO mcp_transport_observations
        (owner_hash,order_id,revision,state,reason,observed_utc) VALUES(%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
        (row["owner_hash"], row["order_id"], row["revision"], row["state"], reason))


def load(factory, subject, order_id, platform):
    with driver_worker.transaction(factory) as cursor:
        return _load(cursor, subject, order_id, platform)


def register(factory, subject, order_id, platform, snapshot, digests, fields):
    try:
        with driver_worker.transaction(factory) as cursor:
            cursor.execute("""INSERT INTO mcp_transport_watches
                (owner_hash,order_id,platform,business_day,identity_hash,evidence_hash,fields_json,scope_hash,
                 before_json,state,registered_utc,updated_utc)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'waiting',UTC_TIMESTAMP(6),UTC_TIMESTAMP(6))""",
                (subject, order_id, platform, snapshot.day, *digests, json.dumps(fields),
                 snapshot.scope, json.dumps(snapshot.before)))
            row = _load(cursor, subject, order_id, platform)
            _event(cursor, row, "baseline")
            return {**row, "reason": "baseline"}
    except IntegrityError as exc:
        if exc.args[0] != 1062:
            raise
        current = load(factory, subject, order_id, platform)
        if current and current["evidence_hash"] == digests[1]:
            return current
        raise ToolProblem("订单编号或同日收货资料已登记，无法唯一对应，请人工核实。") from None


_ALLOWED = {
    "waiting": {"linked", "held", "cancelled"},
    "linked": {"printing", "held", "cancelled"},
    "printing": {"queued", "verify_print", "held"},
    "verify_print": {"queued", "held"},
}


def transition(factory, previous, state, reason, number=None, account=None):
    if (state not in _ALLOWED.get(previous["state"], ())
            or (state == "linked") != bool(number and account)):
        raise ToolProblem("订单当前状态不允许此操作。")
    identity = previous["owner_hash"], previous["order_id"], previous["platform"]
    try:
        with driver_worker.transaction(factory) as cursor:
            current = _load(cursor, *identity, lock=True)
            if not current or current["revision"] != previous["revision"] or current["state"] != previous["state"]:
                raise ToolProblem("本票已由其他请求处理，请查询当前状态。")
            cursor.execute("""UPDATE mcp_transport_watches SET state=%s,waybill_no=COALESCE(waybill_no,%s),
                account_hash=COALESCE(account_hash,%s),revision=revision+1,updated_utc=UTC_TIMESTAMP(6)
                WHERE owner_hash=%s AND order_id=%s AND platform=%s AND revision=%s""",
                (state, number, canonical_sha256(account) if account else None, *identity, current["revision"]))
            if cursor.rowcount != 1:
                raise ToolProblem("未能确认订单状态，禁止重放。")
            changed = _load(cursor, *identity)
            _event(cursor, changed, reason)
            return {**changed, "reason": reason}
    except IntegrityError as exc:
        if exc.args[0] == 1062:
            raise ToolProblem("原站单号已关联其他订单，请人工核实。") from None
        raise


def list_for_day(factory, subject, platform, day):
    """Only this client's watches, not the underlying contact or candidate materials."""
    with driver_worker.transaction(factory) as cursor:
        cursor.execute("""SELECT w.order_id,w.platform,w.business_day,w.state,w.waybill_no,w.revision,o.reason
                         FROM mcp_transport_watches w LEFT JOIN mcp_transport_observations o
                           ON o.owner_hash=w.owner_hash AND o.order_id=w.order_id AND o.revision=w.revision
                         WHERE w.owner_hash=%s AND w.platform=%s AND w.business_day=%s
                         ORDER BY w.order_id LIMIT 20001""", (subject, platform, day))
        rows = cursor.fetchall()
    if len(rows) > 20000 or any(not row["reason"] for row in rows):
        raise ToolProblem("登记记录与状态历史不一致或超出范围，不能认定已全部核对。")
    return rows
