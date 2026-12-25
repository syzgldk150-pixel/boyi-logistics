"""Publish synthetic driver test rows into a disposable daily-sign schema."""

from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from service_v2_plugins.sync_daily_should_sign_v2.payload.business.daily_sign_format import ALERT_COLOR, QUANTITY_COLOR
from service_v2_plugins.sync_daily_should_sign_v2.payload.business.daily_sign_sync_tool import _attach_driver_publication


def publish_driver_sheet(cur, orders, now=None):
    """Replace the current test publication in the caller's transaction, preserving older run records."""
    now = (now or datetime.now(timezone(timedelta(hours=8)))).replace(tzinfo=None, microsecond=0)
    day, run_id = now.date().isoformat(), str(uuid4())
    rows, classes = [], {}
    for no, data in orders.items():
        if isinstance(data, str):
            data = {"signClass": data}
        classes[no] = data.get("signClass", "due")
        rows.append(dict(
            tracking_number=no, r13_plan_sign_at=data.get("due", day + " 23:59:59"),
            goods_name=data.get("goods", "测试货物"), recipient_address=data.get("address", "测试地址"),
            delivery_method=data.get("method", "自提" if classes[no] == "pickup" else "派送"),
            expected_quantity=data.get("total", 2), arrived_quantity=data.get("arrived", 2),
            package_type="纸箱", calculation_trace={"r13_publication": data.get("problem", {})},
        ))
    digest = _attach_driver_publication(rows, classes, day)
    cur.execute("DELETE FROM daily_sign_ledger")
    for row in rows:
        cur.execute("""INSERT INTO daily_sign_ledger
            (tracking_number,r13_current,r13_plan_sign_at,last_seen_r13_at,delivery_method,goods_name,
             expected_quantity,arrived_quantity,recipient_address,package_type,calculation_trace)
            VALUES (%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (row["tracking_number"], row["r13_plan_sign_at"], now, row["delivery_method"], row["goods_name"],
             row["expected_quantity"], row["arrived_quantity"], row["recipient_address"], row["package_type"],
             json.dumps(row["calculation_trace"], ensure_ascii=False)))
    count, red = len(rows), sum(value == "due" for value in classes.values())
    sink = dict(verified=True, record_count=count, snapshot_sha256="b" * 64)
    diagnostics = dict(
        run_id=run_id, published_rows=count, alert_rows=red, driver_publication_sha256=digest,
        problem_query=dict(complete=True, business_date=day),
        persistence_readback=dict(verified=True, publication_sha256="a" * 64),
        sheet_readback=sink, bitable_readback=sink,
        sheet_format_readback=dict(verified=True, alert_count=red, range=f"A2:L{count + 1}",
                                   alert_background_color=ALERT_COLOR, background_color=QUANTITY_COLOR),
    )
    cur.execute("""INSERT INTO daily_sign_sync_runs
        (run_id,started_at,completed_at,status,r13_complete,problems_complete,published_rows,fingerprint,diagnostics_json)
        VALUES (%s,%s,%s,'success',1,1,%s,%s,%s)""", (run_id, now, now, count, "a" * 64, json.dumps(diagnostics)))
    return run_id
