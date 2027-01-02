"""Paired Android devices and the signed-in delivery desk have distinct principals."""

import base64
import datetime as dt
import io
import json
import math
import re
import secrets
from contextlib import contextmanager
from decimal import Decimal
from functools import partial

from PIL import Image, ImageOps
from pymysql.err import IntegrityError

from console.app_support import current_admin_user, hash_admin_password, verify_admin_password
from console.services import driver_scan
from console.services.driver_route import prepare_route, route_settings, save_route_settings
from console.services.driver_updates import UPDATE_ACTIONS, serve_update
from shared import driver_handover, driver_maps
from shared.driver_publication import DELIVERY_CLASSES, load_publication
from shared.driver_printer import PRINTER_ACTIONS, validate_request
from shared.driver_dispatch import (
    BUSY,
    ISSUES,
    PROBLEM_OWNER,
    PROBLEM_STATES,
    PROBLEM_TYPES,
    RECEIPT_CODE_REVIEW,
    RECEIPT_REQUIREMENT_REVIEW,
    ZONE,
    DriverError,
    Unbound,
    assign,
    check,
    complete,
    ready_to_deliver,
    current,
    digest,
    ensure_not_publishing,
    event,
    past_assignment,
    proof_identity,
    read_proof_codes,
    rows,
    settings,
    validate_photos,
)

BARCODE_REVIEW = "条码待核"
ASSISTED_REVIEW = "辅助认单待核"
PUBLIC = "/api/driver/v1/"
DESK = "/dispatch/drivers"
ACTIONS = {
    *UPDATE_ACTIONS,
    *driver_scan.ACTIONS,
    "recognize",
    "logout",
    "claim",
    "print",
    "print-status",
    "history",
    "list",
    "pair",
    "release",
    "proof",
    "issue",
    "login",
    "route",
    "account",
    "monthly",
    "apply-fee",
    "reconcile",
    "contact",
}
MAX_PHOTO = 4_000_000


def _id(value):
    check(isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value), "操作编号无效")
    return value


def _login(cur, action, data, auth):
    if action == "login":
        login = data.get("login", "")
        secret = data.get("password", "")
        check(isinstance(login, str) and isinstance(secret, str) and len(secret) <= 128, "账号或密码有误")
        cur.execute(
            """SELECT f.id,f.name,d.password_hash FROM driver_devices d JOIN finance_delivery_drivers f
            ON d.driver_id=f.id AND f.status='active' WHERE d.login_name=%s AND (d.locked_until IS NULL
            OR d.locked_until<=UTC_TIMESTAMP()) FOR UPDATE""",
            (login,),
        )
        driver = cur.fetchone()
        if not driver or not driver["password_hash"]:
            return None
        if not verify_admin_password(secret, driver["password_hash"]):
            cur.execute(
                """UPDATE driver_devices SET locked_until=IF(failures>=4,UTC_TIMESTAMP()+INTERVAL 15 MINUTE,NULL),
                failures=IF(failures>=4,0,failures+1) WHERE driver_id=%s""",
                (driver["id"],),
            )
            return None
        return driver
    pairing = action == "pair"
    token = data.get("ticket", "") if pairing else auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else ""
    if isinstance(token, str) and re.fullmatch(r"[\w-]{43}", token, re.ASCII):
        field = (
            "d.ticket_hash=%s AND d.ticket_until>UTC_TIMESTAMP()"
            if pairing
            else "d.device_hash=%s AND d.valid_until>UTC_TIMESTAMP()"
        )
        cur.execute(
            """SELECT f.id,f.name FROM driver_devices d JOIN finance_delivery_drivers f
                       ON f.id=d.driver_id AND f.status='active' WHERE """
            + field
            + " FOR UPDATE",
            (digest(token),),
        )
        driver = cur.fetchone()
        if driver:
            return driver
    raise Unbound("绑定码已过期或设备已停用，请联系办公室")


def _jpeg(data, *, screenshot=False, fee_photo=False):
    check(isinstance(data, str) and data.startswith("data:image/jpeg;base64,"), "请拍摄清晰的照片")
    try:
        raw = base64.b64decode(data.split(",", 1)[1], validate=True)
        check(0 < len(raw) <= MAX_PHOTO, "单张照片超过 4 MB，请重拍")
        with Image.open(io.BytesIO(raw)) as image:
            check(
                image.format == "JPEG" and min(image.size) >= (150 if screenshot else 320) and max(image.size) <= 2400,
                "请重新选择清晰的通话截图" if screenshot else "请重新选择清晰的现场照片" if fee_photo else "请拍全纸张后重试",
            )
            image.load()
            if fee_photo:
                clean = io.BytesIO()
                image.convert("RGB").save(clean, format="JPEG", quality=90)
                check(clean.tell() <= MAX_PHOTO, "照片超过 4 MB，请重新选择")
                return clean.getvalue(), set()
            if screenshot:
                return raw, set()
            gray = image.convert("L")
            lo, hi = gray.getextrema()
            check(hi - lo >= 55, "照片太暗或模糊，请重拍")
            codes = read_proof_codes(gray)
    except DriverError:
        raise
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise DriverError("照片不清晰或格式不正确，请重拍") from exc
    return raw, codes


def _proof(cur, driver, data):
    no, version = data.get("no"), data.get("version")
    try:
        pid = _id(data.get("id"))
    except DriverError as exc:
        raise DriverError(str(exc), code="INVALID_PROOF") from exc
    if not isinstance(no, str) or type(version) is not int or (not no and version != 0):
        raise DriverError("照片缺少运单或版本，请联系办公室", code="INVALID_PROOF")
    try:
        sign, codes = _jpeg(data.get("sign"))
        second, other = _jpeg(data["receipt"]) if data.get("receipt") else (None, None)
    except DriverError as exc:
        raise DriverError(str(exc), code="RETAKE") from exc
    a, b = digest(sign), digest(second) if second else None
    if a == b:
        raise DriverError("回单与签收照相同，请重新拍摄", code="RETAKE")
    cur.execute(
        """SELECT tracking_number,driver_id,sign_digest,receipt_digest,revision,state
        FROM driver_proofs WHERE id=%s FOR UPDATE""",
        (pid,),
    )
    prior = cur.fetchone()
    if prior:
        # The desk may have matched an unidentified photo before its first acknowledgement arrived.
        same_task = (prior["tracking_number"], prior["revision"]) == (no, version)
        if (prior["driver_id"], prior["sign_digest"], prior["receipt_digest"]) != (driver, a, b) or (
            not same_task and no
        ):
            raise DriverError("照片编号已被使用，请与办公室核对", code="INVALID_PROOF")
        return {"id": pid, "state": prior["state"]}
    office = False
    if no:
        try:
            row = current(cur, no, version, driver, office=True)
            office = bool(row["handover"] or row["claimedDay"] != str(dt.datetime.now(ZONE).date()))
        except DriverError as exc:
            raise DriverError(str(exc), code="STALE_TASK") from exc
        if row["proof"]:
            raise DriverError("该票已签收或已收图，请与办公室核对", code="PROOF_EXISTS")
        if not office and (not ready_to_deliver(row) or row["issue"]):
            raise DriverError("未到齐或有派送异常，请核实后再提交", code="TASK_BLOCKED")
        if not office and row["receipt"] is True and not second:
            raise DriverError("这票还需要一张回单", code="RETAKE")
    cur.execute(
        """SELECT id FROM driver_proofs WHERE sign_digest IN (%s,%s) OR receipt_digest IN (%s,%s) LIMIT 1""",
        (a, b, a, b),
    )
    if cur.fetchone():
        raise DriverError("照片已提交过，请核对后重新拍摄", code="RETAKE")
    if not no:
        proof_identity("", "", codes)
        owned = [r for r in rows(cur, driver) if r["owner"] and ready_to_deliver(r) and not r["proof"] and not r["issue"]]
        available = len(owned) + len(driver_handover.office_tasks(cur, driver, dt.datetime.now(ZONE).date()))
        if not available or second is not None:
            raise DriverError("没有可核对的待送单", code="TASK_BLOCKED")
        cur.execute("SELECT COUNT(*) n FROM driver_proofs WHERE driver_id=%s AND state='unmatched'", (driver,))
        if cur.fetchone()["n"] >= available:
            raise DriverError("待认单照片已达到待送票数，请办公室核对", code="TASK_BLOCKED")
        cur.execute(
            """INSERT INTO driver_proofs
            (id,tracking_number,driver_id,revision,sign_image,sign_digest,verified_code,state,reason)
            VALUES(%s,'',%s,0,%s,%s,0,'unmatched','待人工认单')""",
            (pid, driver, sign, a),
        )
        return {"id": pid, "state": "unmatched"}
    verified, verified_receipt = proof_identity(no, row["receiptCode"], codes, other)
    reasons = ["跨天补传，请办公室核实"] if office else []
    if row["reviewReason"]:
        reasons.append(row["reviewReason"])
    if not verified:
        reasons.append(BARCODE_REVIEW)
    if not verified_receipt:
        reasons.append(RECEIPT_CODE_REVIEW)
    if data.get("manual") or data.get("source", "barcode") != "barcode":
        reasons.append(ASSISTED_REVIEW)
    if data.get("handover") != "本人入户":
        reasons.append("交付情况待核")
    if row["receipt"] is None or bool(second) != row["receipt"]:
        reasons.append(RECEIPT_REQUIREMENT_REVIEW)
    if row.get("arrivalReview"):
        reasons.append("司机已点齐，到货件数待办公室核实")
    elif row["partialClaim"]:
        reasons.append("曾未到齐")
    if row["detailError"]:
        reasons.append("运单信息待核")
    if row["pay"] is None or float(row["pay"]) != 0:
        reasons.append("到付待核")
    if row["cod"] is None or float(row["cod"]) != 0:
        reasons.append("代收货款待核")
    state = "review" if reasons else "ready" if settings(cur)["automatic"] else "pilot"
    cur.execute(
        """INSERT INTO driver_proofs
      (id,tracking_number,driver_id,revision,sign_image,receipt_image,sign_digest,receipt_digest,verified_code,state,reason)
      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (pid, no, driver, row["version"], sign, second, a, b, verified, state, "、".join(reasons)),
    )
    cur.execute("UPDATE driver_tasks SET proof_id=%s WHERE tracking_number=%s", (pid, no))
    if office:
        cur.execute("""UPDATE driver_tasks SET handover='delivered',handover_reason='已补传签收照，请办公室核实'
                       WHERE tracking_number=%s""", (no,))
    event(cur, f"driver:{driver}", "proof", no, state, driver=driver, revision=version)
    return {"id": pid, "state": state}


def _orders(data):
    orders = data.get("orders")
    check(
        isinstance(orders, list)
        and 1 <= len(orders) <= 50
        and all(isinstance(o, dict) and isinstance(o.get("no"), str) for o in orders),
        "请选择 1 至 50 票",
    )
    check(len({o["no"] for o in orders}) == len(orders), "同一票不能重复选择")
    check(
        all(
            re.fullmatch(r"[A-Z0-9-]{5,40}", o["no"]) and type(o.get("version")) is int and o["version"] > 0
            for o in orders
        ),
        "运单或版本有误，请同步",
    )
    return orders


def _change(cur, driver, action, data):
    actor = f"driver:{driver}"
    orders = sorted(_orders(data), key=lambda x: x["no"])
    # Reuse one verified, share-locked release for the whole transaction.
    publication = load_publication(cur, dt.datetime.now(ZONE), locking=True)
    for order in orders:
        no = order["no"]
        version = order.get("version")
        note = ""
        # Lock the same print job first as the dispatch worker. A sending job cannot be withdrawn.
        if action == "release":
            cur.execute(
                """SELECT id FROM driver_print_jobs WHERE tracking_number=%s AND revision=%s
                AND driver_id=%s AND state='waiting' FOR UPDATE""",
                (no, version, driver),
            )
            queued = cur.fetchall()
        row = current(cur, no, version, None if action == "claim" else driver, publication=publication)
        check(not row["proof"], "已签收或已提交照片")
        check(not row["later"], "本票已标记送达，请先同步核对")
        if action == "claim":
            check(not row["driverId"], "已有人接单，请同步清单")
            check((row["arrived"] or 0) > 0, "到货件数待核")
            assign(cur, row, driver)
        elif action == "release":
            check(not row["retakeReason"], "已送达的重拍单不能撤销接单")
            if "print" in order:
                check(order["print"] == row["print"], "打印状态已变化，请同步并核实出纸再取消")
            if row["print"] == "waiting":
                check(len(queued) == 1, "打印已开始或状态已变化，请同步后核对")
                cur.execute(
                    "UPDATE driver_print_jobs SET state='cancelled' WHERE id=%s AND state='waiting'", (queued[0]["id"],)
                )
                check(cur.rowcount == 1)
                cur.execute(
                    """SELECT state FROM driver_print_jobs WHERE tracking_number=%s AND state<>'cancelled'
                            ORDER BY id DESC LIMIT 1 FOR UPDATE""",
                    (no,),
                )
                previous = cur.fetchone()
                row["print"] = previous["state"] if previous else ""
                cur.execute("UPDATE driver_tasks SET print_state=%s WHERE tracking_number=%s", (row["print"], no))
                note = "已撤回排队打印"
            assign(cur, row, None)
        elif action == "issue":
            ensure_not_publishing(cur, no)
            reason = data.get("reason")
            check(reason in (*ISSUES, ""), "请选择异常原因")
            cur.execute("UPDATE driver_tasks SET issue=%s WHERE tracking_number=%s", (reason, no))
            note = reason or "恢复派送"
        elif action == "print":
            key = _id(data.get("requestId"))
            reprint = data.get("reprint") is True
            cur.execute(
                "SELECT driver_id,revision,reprint FROM driver_print_jobs WHERE request_id=%s AND tracking_number=%s FOR UPDATE",
                (key, no),
            )
            existing = cur.fetchone()
            if existing:
                check((existing["driver_id"], existing["revision"], existing["reprint"]) == (driver, version, reprint))
                continue
            check(not row["issue"] and not row["retakeReason"] and row["print"] not in BUSY,
                  "正在打印或有异常，请先核对")
            if row["print"] == "unknown":
                check(order.get("confirmedNoPaper") is True, "请先核对打印结果，确认未出纸后才能补打")
            else:
                check("confirmedNoPaper" not in order, "打印状态已变化，请同步后核对")
            check(bool(row["print"]) == reprint, "请同步后使用补打，防止重复出纸")
            cur.execute(
                """INSERT INTO driver_print_jobs(request_id,tracking_number,driver_id,revision,reprint,state)
                           VALUES(%s,%s,%s,%s,%s,'waiting')""",
                (key, no, driver, version, reprint),
            )
            cur.execute("UPDATE driver_tasks SET print_state='waiting' WHERE tracking_number=%s", (no,))
            note = "已确认未出纸，补打" if row["print"] == "unknown" else "补打" if reprint else ""
        else:
            raise DriverError("不支持此操作")
        event(
            cur,
            actor,
            action,
            no,
            note,
            driver=driver,
            revision=version + 1 if action == "claim" else version,
        )


DIAL_TARGETS = {"recipient": "收货人", "sender": "发货人", "senderSite": "发货网点"}


POOL_DIAL_PREFIX = "接单前 · 收货人 · "
POOL_DIAL_PENDING = POOL_DIAL_PREFIX + "已点击拨号"
RECIPIENT_DIAL_STATES = {
    "已打开拨号": "opened",
    "未打开拨号": "failed",
    POOL_DIAL_PENDING: "pending",
    POOL_DIAL_PREFIX + "已打开拨号": "opened",
    POOL_DIAL_PREFIX + "未打开拨号": "failed",
}


def _recipient_dials(cur, did, numbers):
    """Only visible waybills and recipient taps. Keep each driver's most recent outcome and total."""
    grouped = {no: {} for no in numbers}
    if not grouped:
        return {}
    cur.execute(
        """SELECT e.id,e.tracking_number,e.task_driver_id,e.detail,e.tapped_at,f.name
        FROM driver_events e LEFT JOIN finance_delivery_drivers f ON f.id=e.task_driver_id
        WHERE e.action='dial' AND e.tracking_number IN (""" + ",".join(["%s"] * len(grouped)) + """)
        AND e.detail IN (""" + ",".join(["%s"] * len(RECIPIENT_DIAL_STATES)) + """)
        ORDER BY e.id DESC""",
        (*grouped, *RECIPIENT_DIAL_STATES),
    )
    for event in cur.fetchall():
        calls = grouped[event["tracking_number"]]
        author = event["task_driver_id"]
        if author not in calls:
            calls[author] = {
                "name": event["name"] or "司机姓名待核",
                "mine": author == did,
                "count": 0,
                "at": event["tapped_at"].strftime("%m-%d %H:%M") if event["tapped_at"] else "",
                "state": RECIPIENT_DIAL_STATES[event["detail"]],
                "lastId": str(event["id"]),
            }
        calls[author]["count"] += 1
    return {no: list(calls.values()) for no, calls in grouped.items()}


def _pool_dial(cur, did, data, uid, no, version, at, *, scan_row=None):
    """A tap reserves only a log entry. A delayed dialer result never authorizes a new lookup."""
    check(data.get("kind") == "dial" and data.get("target") == "recipient", "待派只可拨打收货人电话")
    check(not {"screen", "description", "reason", "submitProblem", "dialId"}.intersection(data), "请接单后登记异常")
    # Serialize simultaneous lookups on this ticket before reading the latest recipient taps.
    if "opened" not in data:
        row = scan_row if scan_row is not None else current(cur, no, version, pool_dial=True)
        check(not row["driverId"] and not row["proof"], "这票已不在待派，请同步清单")
        check(row["phone"] and row["phoneHint"], "暂无可拨打的收货人电话，请联系办公室")
    cur.execute(
        """SELECT id,action,tracking_number,task_driver_id,task_revision,tapped_at,detail
        FROM driver_events WHERE client_id=%s FOR UPDATE""",
        (uid,),
    )
    prior = cur.fetchone()
    if prior:
        check(
            (prior["action"], prior["tracking_number"], prior["task_driver_id"], prior["task_revision"], prior["tapped_at"])
            == ("dial", no, did, version, at),
            "联系记录编号重复",
        )
    if "opened" in data:
        check(prior and type(data["opened"]) is bool, "请先从待派点击拨号")
        detail = POOL_DIAL_PREFIX + ("已打开拨号" if data["opened"] else "未打开拨号")
        check(prior["detail"] in (POOL_DIAL_PENDING, detail), "拨号结果已登记，请勿重复提交")
        if prior["detail"] == POOL_DIAL_PENDING:
            cur.execute("UPDATE driver_events SET detail=%s WHERE id=%s", (detail, prior["id"]))
        return {"id": uid}

    check(not prior or prior["detail"] == POOL_DIAL_PENDING, "拨号已处理，请重新点击")
    if not prior:
        calls = _recipient_dials(cur, did, [no])[no]
        latest = next((call for call in calls if not call["mine"]), None)
        if latest and latest["lastId"] != data.get("seenOther"):
            return {"id": uid, "no": no, "version": version, "changed": True, "recipientDials": calls}
        cur.execute(
            """INSERT INTO driver_events(actor,action,tracking_number,detail,task_driver_id,task_revision,client_id,tapped_at)
            VALUES(%s,'dial',%s,%s,%s,%s,%s,%s)""",
            (f"driver:{did}", no, POOL_DIAL_PENDING, did, version, uid, at),
        )
    return {"id": uid, "no": no, "version": version, "phone": row["phone"]}


def contact(cur, did, data, *, scan_row=None):
    """Store the device action once, even when the acknowledgement is lost."""
    uid, no = _id(data.get("id")), data.get("no")
    version, stamp = data.get("version"), data.get("at")
    check(isinstance(no, str) and re.fullmatch(r"[A-Z0-9-]{5,40}", no) and type(version) is int and version > 0)
    check(type(stamp) is int and 0 < stamp < 4_102_444_800_000, "请核对手机时间")
    at = dt.datetime.fromtimestamp(stamp // 1000, ZONE).replace(tzinfo=None, microsecond=(stamp % 1000) * 1000)
    if data.get("poolDial") is True:
        return _pool_dial(cur, did, data, uid, no, version, at, scan_row=scan_row)
    kind = data.get("kind")
    check(kind in ("dial", "contact"))
    target = data.get("target", "recipient")  # 2.0.1 could only dial the recipient.
    check(isinstance(target, str) and target in DIAL_TARGETS, "请选择联系对象")
    prefix = "" if target == "recipient" else DIAL_TARGETS[target] + " · "
    parent = None
    picture = None
    if kind == "dial":
        check(type(data.get("opened")) is bool and not data.get("screen"))
        note = "已打开拨号" if data["opened"] else "未打开拨号"
    else:
        note = data.get("reason")
        check(note in ISSUES, "请选择异常原因")
        check(not prefix or note == "电话不通", "联系对象与原因不符")
        if data.get("dialId"):
            parent = _id(data["dialId"])
        if data.get("screen"):
            picture, _ = _jpeg(data["screen"], screenshot=True)
    problem_type = PROBLEM_TYPES.get(note) if kind == "contact" and target == "recipient" else None
    confirmed = data.get("submitProblem", False)
    description = data.get("description")
    check(type(confirmed) is bool, "请确认问题件上报方式")
    if confirmed or "description" in data:
        check(problem_type and picture, "此类问题件需提供收货人通话截图")
        check(isinstance(description, str) and 0 < len(description.strip()) <= 200, "请填写 200 字以内的问题说明")
        description = description.strip()
        check(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", description), "说明中包含无效字符")
    # Older apps only record a contact. They cannot authorize publishing a screenshot.
    ack = {"id": uid, "problemReportProtocol": 1} if description else {"id": uid}
    note = prefix + note

    cur.execute(
        """SELECT e.action,e.task_driver_id,e.task_revision,e.tracking_number,e.detail,e.tapped_at,
        e.dial_id,SHA2(i.jpeg,256) image_hash,p.description,p.driver_confirmed FROM driver_events e
        LEFT JOIN driver_event_images i ON i.event_id=e.id
        LEFT JOIN driver_problem_reports p ON p.event_id=e.id WHERE e.client_id=%s FOR UPDATE""",
        (uid,),
    )
    prior = cur.fetchone()
    if prior:
        check(
            (
                prior["action"],
                prior["task_driver_id"],
                prior["task_revision"],
                prior["tracking_number"],
                prior["detail"],
                prior["tapped_at"],
                prior["dial_id"],
                prior["image_hash"],
            )
            == (kind, did, version, no, note, at, parent, digest(picture) if picture else None),
            "联系记录编号重复",
        )
        check(prior["description"] == description and bool(prior["driver_confirmed"]) == confirmed,
              "联系记录内容已变化，请核对")
        return ack

    cur.execute("SELECT driver_id,revision,proof_id,claimed_day,handover,delivery_progress FROM driver_tasks WHERE tracking_number=%s FOR UPDATE", (no,))
    task = cur.fetchone()
    current_owner = bool(task and task["driver_id"] == did and task["revision"] == version)
    if not current_owner:
        # A late offline report belongs to the original assignee. Do not change a later dispatch.
        cur.execute(
            """SELECT id FROM driver_events WHERE tracking_number=%s AND task_driver_id=%s
            AND task_revision=%s AND action IN ('claim','assign','retake') LIMIT 1""",
            (no, did, version),
        )
        check(cur.fetchone(), "该票没有本人的接单记录")
    if parent:
        cur.execute(
            """SELECT id FROM driver_events WHERE client_id=%s AND action='dial' AND task_driver_id=%s
            AND task_revision=%s AND tracking_number=%s AND detail IN (%s,%s)""",
            (parent, did, version, no, prefix + "已打开拨号", prefix + "未打开拨号"),
        )
        check(cur.fetchone(), "请先同步本票的拨号记录")
    active = False
    if (kind == "contact" and current_owner and not task["proof_id"]
            and not past_assignment(task, dt.datetime.now(ZONE).date())
            and task["delivery_progress"] not in driver_handover.PHOTO):
        ensure_not_publishing(cur, no)
        matched = rows(cur, numbers=[no])
        if len(matched) == 1 and not matched[0]["proof"] and not matched[0]["reviewReason"]:
            cur.execute("UPDATE driver_tasks SET issue=%s WHERE tracking_number=%s", (note, no))
            active = True
    cur.execute(
        """INSERT INTO driver_events(actor,action,tracking_number,detail,task_driver_id,task_revision,
        client_id,tapped_at,dial_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (f"driver:{did}", kind, no, note, did, version, uid, at, parent),
    )
    event_id = cur.lastrowid
    if picture:
        cur.execute("INSERT INTO driver_event_images(event_id,jpeg) VALUES(%s,%s)", (event_id, picture))
    if description:
        state = "ready" if active and confirmed else "review"
        cur.execute(
            """INSERT INTO driver_problem_reports
            (event_id,problem_type,description,driver_confirmed,owner_type,state,operator,reason)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
            (event_id, problem_type, description, confirmed, PROBLEM_OWNER, state, f"driver:{did}",
             "" if active else "接单状态已变化，仅留存记录"),
        )
    return {**ack, "active": active}


def history(cur, no):
    cur.execute(
        """SELECT e.task_driver_id,COALESCE(f.name,e.actor) name, COUNT(*) attempts,
        SUM(SUBSTRING_INDEX(e.detail,' · ',-1)='已打开拨号') opened,MAX(e.tapped_at) last_tap
        FROM driver_events e LEFT JOIN finance_delivery_drivers f ON f.id=e.task_driver_id
        WHERE e.action='dial' AND (%s='' OR e.tracking_number=%s)
        GROUP BY e.task_driver_id,f.name,e.actor ORDER BY last_tap DESC""",
        (no, no),
    )
    dials = [
        {"name": r["name"], "count": r["attempts"], "opened": int(r["opened"]), "last": str(r["last_tap"])[:19]}
        for r in cur.fetchall()
    ]
    cur.execute(
        """SELECT e.id,e.action,e.tracking_number,e.created_at,e.tapped_at,
        EXISTS(SELECT 1 FROM driver_event_images i WHERE i.event_id=e.id) hasImage,
        p.problem_type problemType,p.state problemState,p.description,
        CASE WHEN e.action='assign'  THEN COALESCE(target.name,'退回公共待派') ELSE e.detail END detail,
        COALESCE(f.name,e.actor) actor
        FROM driver_events e LEFT JOIN driver_problem_reports p ON p.event_id=e.id
        LEFT JOIN finance_delivery_drivers f ON CONCAT('driver:',f.id)=BINARY e.actor
        LEFT JOIN finance_delivery_drivers target ON CAST(target.id AS CHAR)=BINARY e.detail AND e.action='assign'
        WHERE e.tracking_number IS NOT NULL AND (%s='' OR e.tracking_number=%s)
        ORDER BY e.id DESC LIMIT 200""",
        (no, no),
    )
    events = []
    for row in cur.fetchall():
        tapped = row.pop("tapped_at")
        if row["action"] == "dial" and row["detail"] in ("已打开拨号", "未打开拨号"):
            row["detail"] = DIAL_TARGETS["recipient"] + " · " + row["detail"]
        events.append(dict(row, created_at=str(row["created_at"]), tappedAt=str(tapped)[:19] if tapped else ""))
    result = {"events": events, "dials": dials}
    if not no:
        return result
    # Keep the full per-ticket audit independent of the latest 200 general operations.
    cur.execute(
        """SELECT UNIX_TIMESTAMP(e.created_at) stamp,e.action,e.task_revision revision,
                  COALESCE(actor.name,e.actor) actor,driver.name driver
           FROM driver_events e
           LEFT JOIN finance_delivery_drivers actor ON CONCAT('driver:',actor.id)=BINARY e.actor
           LEFT JOIN finance_delivery_drivers driver ON driver.id=e.task_driver_id
           WHERE e.tracking_number=%s AND e.action IN ('claim','assign','release','day_release')
           ORDER BY e.id DESC""", (no,),
    )
    result["assignments"] = [
        dict(at=_local_time(r["stamp"]), action=r["action"], actor=r["actor"], driver=r["driver"] or "",
             revision=r["revision"]) for r in cur.fetchall()
    ]
    cur.execute(
        """SELECT UNIX_TIMESTAMP(j.created_at) stamp,UNIX_TIMESTAMP(j.updated_at) updated,
                  f.name driver,j.revision,j.reprint,j.state,j.reason
           FROM driver_print_jobs j LEFT JOIN finance_delivery_drivers f ON f.id=j.driver_id
           WHERE j.tracking_number=%s ORDER BY j.id DESC""", (no,),
    )
    result["prints"] = [
        dict(at=_local_time(r["stamp"]), updatedAt=_local_time(r["updated"]), driver=r["driver"] or "",
             revision=r["revision"], reprint=bool(r["reprint"]), state=r["state"], reason=r["reason"] or "")
        for r in cur.fetchall()
    ]
    return result


def _print_status(cur, driver, data):
    key = _id(data.get("requestId"))
    orders = _orders(data)
    numbers = [o["no"] for o in orders]
    cur.execute(
        """SELECT t.tracking_number,t.revision,j.state,j.reason FROM driver_tasks t
        LEFT JOIN driver_print_jobs j ON j.tracking_number=t.tracking_number AND j.driver_id=t.driver_id
            AND j.revision=t.revision AND j.request_id=%s
        WHERE t.driver_id=%s AND t.tracking_number IN ("""
        + ",".join(["%s"] * len(numbers))
        + ")",
        (key, driver, *numbers),
    )
    jobs = {(row["tracking_number"], row["revision"]): row for row in cur.fetchall()}
    result = []
    for order in orders:
        no, version = order["no"], order["version"]
        job = jobs.get((no, version))
        if not job:
            raise DriverError("接单状态已变化，请同步清单", code="STALE_TASK")
        result.append(
            dict(
                no=no,
                version=version,
                found=job["state"] is not None,
                print=job["state"] or "",
                printReason=job["reason"] or "",
            )
        )
    return {"requestId": key, "rows": result}


def _local_time(stamp):
    return dt.datetime.fromtimestamp(int(stamp), ZONE).strftime("%Y-%m-%d %H:%M:%S")


def _driver_history(cur, driver, data):
    """Return only this assignment. No other driver identities, screenshots or platform credentials."""
    order = _orders({"orders": [data]})[0]
    key = (order["no"], driver, order["version"])
    cur.execute("""SELECT 1 FROM driver_tasks WHERE tracking_number=%s AND driver_id=%s AND revision=%s""", key)
    if not cur.fetchone():
        raise DriverError("接单状态已变化，请同步清单", code="STALE_TASK")
    cur.execute(
        """SELECT e.action,e.detail,e.tapped_at,UNIX_TIMESTAMP(e.created_at) stamp,
            EXISTS(SELECT 1 FROM driver_event_images i WHERE i.event_id=e.id) has_image
        ,p.problem_type,p.description,p.state problem_state
        FROM driver_events e LEFT JOIN driver_problem_reports p ON p.event_id=e.id
        WHERE e.tracking_number=%s AND e.task_driver_id=%s AND e.task_revision=%s
        AND e.action IN ('dial','contact','issue','resolve','retake') ORDER BY e.id DESC""",
        key,
    )
    events = []
    for record in cur.fetchall():
        action, detail = record["action"], record["detail"]
        if action == "dial" and detail in ("已打开拨号", "未打开拨号"):
            detail = "收货人 · " + detail
        elif action == "resolve":
            action, detail = "issue", "办公室已恢复派送"
        elif action == "retake":
            action, detail = "proof", "办公室要求重拍" + (" · " + detail if detail else "")
        if record.get("problem_type"):
            status = PROBLEM_STATES[record["problem_state"]]
            detail = f"{record['problem_type']} · {status} · {record['description']}"
        at = record["tapped_at"]
        events.append(
            dict(
                action=action,
                at=str(at)[:19] if at else _local_time(record["stamp"]),
                detail=detail,
                hasImage=bool(record["has_image"]),
            )
        )
    cur.execute(
        """SELECT reprint,state,reason,UNIX_TIMESTAMP(updated_at) stamp FROM driver_print_jobs
        WHERE tracking_number=%s AND driver_id=%s AND revision=%s ORDER BY id DESC""",
        key,
    )
    print_labels = {
        "waiting": "排队中",
        "sending": "正在发送",
        "cancelled": "已取消",
        "queued": "打印机已接收，请核对出纸",
        "failed": "打印失败",
        "unknown": "打印结果待核",
    }
    for job in cur.fetchall():
        label = ("补打" if job["reprint"] else "打印") + " · " + print_labels.get(job["state"], "状态待核")
        events.append(
            dict(
                action="print",
                at=_local_time(job["stamp"]),
                hasImage=False,
                detail=label + (" · " + job["reason"] if job["reason"] else ""),
            )
        )
    cur.execute(
        """SELECT state,UNIX_TIMESTAMP(updated_at) stamp,receipt_image IS NOT NULL has_receipt
        FROM driver_proofs WHERE tracking_number=%s AND driver_id=%s AND revision=%s""",
        key,
    )
    proof_labels = {
        "review": "办公室待核",
        "pilot": "试跑待核",
        "checked": "试跑已核对",
        "ready": "待提交融辉",
        "sending": "正在提交或核验",
        "unknown": "结果待核",
        "signed": "已签收",
        "verify": "待回查融辉",
    }
    for proof in cur.fetchall():
        label = ("签收照和回单" if proof["has_receipt"] else "签收照") + "已收图"
        events.append(
            dict(
                action="proof",
                at=_local_time(proof["stamp"]),
                hasImage=False,
                detail=label + " · " + proof_labels.get(proof["state"], "状态待核"),
            )
        )
    return {"events": sorted(events, key=lambda e: e["at"], reverse=True)}


@contextmanager
def _route_cursor(repository):
    with repository.connect() as con, con.cursor() as cur:
        yield cur


def mobile(cur, action, data, auth, *, config=None, defer_route=False, route_connection=None, supports_future=False,
           live_scan=None):
    driver = _login(cur, action, data, auth)
    if not driver:
        return {"error": "账号或密码错误，连续 5 次失败后请等 15 分钟"}
    did = driver["id"]
    profile = f"driver-v2-{did}"
    result = {"profile": profile, "name": driver["name"], "proofProtocol": 2, "problemReportProtocol": 1}
    if action in ("pair", "login"):
        check(data.get("expected", "") in ("", profile), "手机还有其他司机的照片，请先联系办公室")
        token = secrets.token_urlsafe(32)
        cur.execute(
            """UPDATE driver_devices SET failures=0,locked_until=NULL,ticket_hash=NULL,ticket_until=NULL,device_hash=%s,
            valid_until=UTC_TIMESTAMP()+INTERVAL 90 DAY,bound_at=UTC_TIMESTAMP() WHERE driver_id=%s""",
            (digest(token), did),
        )
        result["session"] = token
        event(cur, f"driver:{did}", "bound")
    elif action == "logout":
        cur.execute("UPDATE driver_devices SET device_hash=NULL,valid_until=NULL WHERE driver_id=%s", (did,))
        event(cur, f"driver:{did}", "logout")
        return {"ok": True}
    elif action in {"monthly", "apply-fee", "reconcile"}:
        from shared.driver_monthly import mobile_ledger

        if action == "apply-fee" and "photo" in data:
            photo, _ = _jpeg(data["photo"], fee_photo=True)
            data = {**data, "photo": photo}
        return mobile_ledger(cur, did, action, data)
    elif action == "account":
        from shared.driver_account import statement

        return statement(cur, did)
    elif action == "history":
        return _driver_history(cur, did, data)
    elif action == "print-status":
        return _print_status(cur, did, data)
    elif action == "recognize":
        from console.ocr_providers import recognize_line_number

        raw, codes = _jpeg(data.get("crop"))
        # A server-side barcode read can save an OCR request. It still only suggests a
        # candidate, since the full photo must be verified on receipt.
        detected = codes or {recognize_line_number(config, raw, delivery=True)}
        eligible = {r["no"]: r for r in rows(cur, did) if r["owner"] and ready_to_deliver(r) and not r["proof"] and not r["issue"]}
        candidates = {
            no for no in eligible
            if any(code == no or (code.startswith(no) and re.fullmatch(r"[0-9]{4}", code[len(no):])) for code in detected)
        }
        if len(candidates) != 1:
            raise DriverError("未识别出本人唯一待送单，可交办公室认单", code="OCR_CONFLICT")
        no = candidates.pop()
        proof_identity(no, eligible[no]["receiptCode"], detected)
        return {"no": no}
    elif driver_scan.needs_read(action, data):
        check(live_scan and live_scan[0] == did, "请重新扫码核对")
        row = driver_scan.decision(cur, did, action, data, live_scan[1])
        if action == "scan-lookup":
            row["recipientDials"] = _recipient_dials(cur, did, [row["no"]])[row["no"]]
            return {"profile": profile, "row": row}
        if action == "contact":
            return contact(cur, did, data, scan_row=row)
    elif action == "contact":
        return contact(cur, did, data)
    elif action == "proof":
        return _proof(cur, did, data)
    elif action == "route":
        if isinstance(data, dict) and data.get("step") == "locate":
            check(data.get("scope") == "pool" and set(data) == {"scope", "step", "orders"}, "请核对待派定位范围")
            check(defer_route and route_connection is not None, "请稍后重新定位")
            # Device authentication must finish before calling AMap or opening a new transaction.
            return partial(driver_maps.locate_pool, route_connection, did, data["orders"])
        job = prepare_route(cur, did, data)
        return job if defer_route else job()
    elif action != "list":
        _change(cur, did, action, data)
    snapshot = dt.datetime.now(ZONE)
    if action == "list":
        driver_handover.progress(cur, did, data, snapshot)
    result.update(businessDay=str(snapshot.date()), rolloverProtocol=1,
                  officeTasks=driver_handover.office_tasks(cur, did, snapshot.date()))
    publication = load_publication(cur, snapshot)
    result["signPublication"] = publication[0]
    result["rows"] = rows(cur, did, now=snapshot, publication=publication)
    if action == "scan-claim":
        # A concurrent withdrawal or change in the formal quantities must abort both writes together.
        assigned = next((r for r in result["rows"] if r["no"] == data["no"]), None)
        check(assigned and assigned["owner"] == "me" and assigned["scanClaim"] and not assigned["signed"]
              and (data["mode"] != "confirm" or assigned["physicalConfirmed"])
              and (data["mode"] != "claim" or ready_to_deliver(assigned)), "运单或派送范围已变化，请刷新到货")
    if not supports_future:
        # Older apps block their entire pool on an unknown class. Keep their assigned work visible.
        result["rows"] = [row for row in result["rows"] if row["owner"] or row["signClass"] != "future"]
    calls = _recipient_dials(cur, did, [row["no"] for row in result["rows"]])
    for row in result["rows"]:
        row["recipientDials"] = calls[row["no"]]
    result.update(scanProtocol=1, routeProtocol=1, routeSettings=route_settings(cur), poolDialProtocol=1, poolRouteProtocol=1)
    cur.execute(
        """SELECT id,UNIX_TIMESTAMP(created_at) stamp FROM driver_proofs
        WHERE driver_id=%s AND state='unmatched' ORDER BY created_at DESC""",
        (did,),
    )
    result["unmatched"] = [dict(id=r["id"], at=_local_time(r["stamp"])) for r in cur.fetchall()]
    if action == "print":
        result["message"] = "已登记打印任务，请在「送货」核对出纸"
    return result


def dashboard(cur):
    cur.execute("""SELECT f.id,f.name,d.login_name,d.password_hash IS NOT NULL enabled,COALESCE(d.valid_until>UTC_TIMESTAMP(),0) bound
        FROM finance_delivery_drivers f LEFT JOIN driver_devices d ON d.driver_id=f.id
        WHERE f.status='active' ORDER BY f.name""")
    people = cur.fetchall()
    cur.execute("""SELECT p.id,p.driver_id,f.name,p.created_at FROM driver_proofs p
        JOIN finance_delivery_drivers f ON f.id=p.driver_id WHERE p.state='unmatched' ORDER BY p.created_at""")
    inbox = [dict(r, created_at=str(r["created_at"])) for r in cur.fetchall()]
    cur.execute(
        "SELECT MAX(completed_at) stamp FROM arrival_stat_runs WHERE status='success' AND is_active=1 AND business_date<=%s",
        (dt.datetime.now(ZONE).date(),),
    )
    stamp = cur.fetchone()["stamp"]
    now = dt.datetime.now(ZONE)
    publication = load_publication(cur, now)
    meta, by_no = publication
    tasks = rows(cur, now=now, publication=publication, desk=True)
    published = [row["no"] for row in tasks if row["published"]]
    check(len(published) == len(by_no) and set(published) == set(by_no), "飞书应签清单与派送明细不一致，请刷新核对")
    cur.execute("""SELECT tracking_number,COUNT(*) n FROM driver_events WHERE action='dial' GROUP BY tracking_number""")
    totals = {r["tracking_number"]: r["n"] for r in cur.fetchall()}
    cur.execute("""SELECT p.event_id id,p.problem_type,p.description,p.owner_type,p.state,p.attempt,p.reason,p.driver_confirmed,p.guid,
        e.tracking_number,e.created_at,f.name FROM driver_problem_reports p JOIN driver_events e ON e.id=p.event_id
        JOIN finance_delivery_drivers f ON e.task_driver_id=f.id
        WHERE p.state NOT IN ('verified','closed') ORDER BY e.created_at,e.id""")
    reports = [dict(r, created_at=str(r["created_at"])) for r in cur.fetchall()]
    config = settings(cur)
    for task in tasks:
        task["canReviewSign"] = config["automatic"] and _reviewable(task, now.date())
        task["dialCount"] = totals.get(task["no"], 0)
    return {
        "drivers": people,
        "inbox": inbox,
        "reports": reports,
        "arrivalReports": driver_scan.pending_reports(cur),
        "routeSettings": route_settings(cur),
        "rows": tasks,
        "arrival": str(stamp or "尚无成功快照"),
        "signPublication": meta,
        "r13": meta["at"] or meta["message"] or "应签未同步",
        **config,
    }


def _driver(cur, did):
    cur.execute("SELECT id FROM finance_delivery_drivers WHERE id=%s AND status='active' FOR UPDATE", (did,))
    check(cur.fetchone(), "请选择在用司机")


PROBLEM_ACTIONS = {"publishProblem", "verifyProblem", "closeProblem"}


def _problem_action(cur, op, data, actor):
    key = data.get("eventId")
    check(type(key) is int and key > 0 and type(data.get("attempt")) is int)
    cur.execute(
        """SELECT p.*,e.tracking_number,e.task_driver_id,e.task_revision,e.detail
        FROM driver_problem_reports p JOIN driver_events e ON e.id=p.event_id
        WHERE p.event_id=%s AND e.action='contact' FOR UPDATE""", (key,)
    )
    row = cur.fetchone()
    check(row and row["tracking_number"] == data.get("no") and row["attempt"] == data["attempt"],
          "问题件已变化，请刷新核对")
    if op == "verifyProblem":
        check(row["state"] == "unknown", "只有结果不明的任务可以回查")
        state, note = "verify", "只回查融辉"
    elif op == "closeProblem":
        check(row["state"] in ("review", "failed"), "请先核对融辉结果")
        state, note = "closed", "办公室结束审核，未上传"
    else:
        check(row["state"] == "failed" and row["driver_confirmed"] and not row["guid"], "不允许重复上传")
        task = current(cur, row["tracking_number"], row["task_revision"], row["task_driver_id"])
        check(not task["proof"] and task["issue"] == row["detail"], "运单已恢复或派送状态变化")
        state, note = "ready", "办公室确认重试"
    cur.execute("""UPDATE driver_problem_reports SET state=%s,attempt=attempt+1,operator=%s,reason=''
                   WHERE event_id=%s""", (state, actor, key))
    event(cur, actor, "problem", row["tracking_number"], note, driver=row["task_driver_id"], revision=row["task_revision"])
    return {}


def _reviewable(row, today):
    # Only the initial barcode/assisted-reading hold is resolvable here. No generic
    # override for a platform failure, an uncertain write or an overnight handoff.
    return bool(
        row["proofState"] == "review" and row["proofId"] and row["driverId"]
        and set(row["reason"].split("、")) <= {BARCODE_REVIEW, ASSISTED_REVIEW}
        and row["published"] and row["signClass"] in DELIVERY_CLASSES
        and row["claimedDay"] == str(today) and not row["handover"]
        and not (row["signed"] or row["abnormalSign"] or row["issue"] or row["reviewReason"])
        and complete(row) and not row["partialClaim"] and not row["arrivalReview"]
        and not row["detailError"] and not row["receiptSent"]
        and row["receipt"] is row["hasReceipt"] and (not row["receipt"] or row["receiptCode"])
        and all(row[key] is not None and Decimal(row[key]).is_zero() for key in ("pay", "cod"))
    )


def _photo_version(pid, images):
    return digest("|".join([pid, *(digest(raw) for raw in images if raw)]))


def _review_sign(cur, row, data, actor):
    check(data.get("confirmed") is True, "请先核对原图和实际交付情况")
    check(_reviewable(row, dt.datetime.now(ZONE).date()), "当前不允许提交，请刷新核对签收状态和派送条件")
    check(data.get("proofId") == row["proofId"] and type(data.get("total")) is int
          and data["total"] == row["total"] and data.get("receipt") is row["receipt"],
          "签收照片、件数或回单要求已变化，请重新核对")
    check(settings(cur, locking=True)["automatic"], "本站未开启融辉签收提交，请由办公室处理")
    _driver(cur, row["driverId"])
    cur.execute("""SELECT id,tracking_number,sign_image,receipt_image,sign_digest,receipt_digest,reason
        FROM driver_proofs WHERE id=%s AND tracking_number=%s AND driver_id=%s AND revision=%s
        AND state='review' AND signed_at IS NULL AND receipt_at IS NULL FOR UPDATE SKIP LOCKED""",
        (row["proofId"], row["no"], row["driverId"], row["version"]))
    proof = cur.fetchone()
    check(proof and proof["reason"] == row["reason"] and bool(proof["receipt_image"]) is row["receipt"],
          "凭证已变化或正在处理，请刷新核对")
    check(data.get("photoVersion") == _photo_version(proof["id"], (proof["sign_image"], proof["receipt_image"])),
          "请重新打开详情核对本次原图")
    cur.execute("""SELECT id FROM driver_events WHERE tracking_number=%s AND task_driver_id=%s
        AND task_revision=%s AND action IN ('review_sign','sign_result','verify') LIMIT 1 FOR UPDATE""",
        (row["no"], row["driverId"], row["version"]))
    check(not cur.fetchone(), "本次派送已有提交或回查记录，请只回查融辉")
    validate_photos(proof, row)
    cur.execute("""UPDATE driver_proofs SET verified_code=1,state='ready',reason=''
        WHERE id=%s AND state='review'""", (proof["id"],))
    check(cur.rowcount == 1, "签收状态已变化，请刷新核对")
    event(cur, actor, "review_sign", row["no"], "已核对本人入户和签收凭证，待提交融辉",
          driver=row["driverId"], revision=row["version"])
    return {"state": "ready", "no": row["no"]}


def admin(cur, op, data, actor, superuser, *, can_publish=False):
    if op == driver_scan.CLOSE:
        return driver_scan.office(cur, actor, op, data)
    if op in PROBLEM_ACTIONS:
        check(superuser or can_publish, "需要问题件处理操作权限")
        return _problem_action(cur, op, data, actor)

    did = data.get("driver")
    if op == "account":
        check(superuser, "请由超级管理员设置账号")
        _driver(cur, did)
        login = data["login"].strip()
        secret = data["password"]
        check(
            re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", login) and isinstance(secret, str) and 8 <= len(secret) <= 128,
            "账号用 3 至 40 位字母、数字或 ._- ，密码至少 8 位",
        )
        cur.execute(
            "SELECT driver_id FROM driver_devices WHERE login_name=%s AND driver_id<>%s FOR UPDATE", (login, did)
        )
        check(not cur.fetchone(), "该账号已被其他司机使用")
        cur.execute("""INSERT IGNORE INTO driver_devices(driver_id,changed_by) VALUES(%s,%s)""", (did, actor))
        cur.execute(
            """UPDATE driver_devices SET login_name=%s,password_hash=%s,failures=0,locked_until=NULL,
            device_hash=NULL,valid_until=NULL,ticket_hash=NULL,changed_by=%s WHERE driver_id=%s""",
            (login, hash_admin_password(secret), actor, did),
        )
        event(cur, actor, op, detail=did)
        return {}
    if op in ("activate", "revoke"):
        check(superuser, "请由超级管理员管理设备")
        _driver(cur, did)
        ticket = secrets.token_urlsafe(32) if op == "activate" else ""
        cur.execute(
            """INSERT INTO driver_devices(driver_id,ticket_hash,ticket_until,changed_by)
            VALUES(%s,%s,UTC_TIMESTAMP()+INTERVAL 5 MINUTE,%s)
            ON DUPLICATE KEY UPDATE ticket_hash=VALUES(ticket_hash),ticket_until=VALUES(ticket_until),
            changed_by=VALUES(changed_by)""",
            (did, digest(ticket) if ticket else None, actor),
        )
        if not ticket:
            cur.execute(
                "UPDATE driver_devices SET device_hash=NULL,valid_until=NULL,password_hash=NULL WHERE driver_id=%s",
                (did,),
            )
        event(cur, actor, op, detail=did)
        return {"qr": "BOYI2|" + ticket} if ticket else {}
    if op == "settings":
        check(superuser, "请由超级管理员修改设置")
        auto = data["automatic"]
        check(type(auto) is bool, "请选择签收方式")
        if auto and not settings(cur)["automatic"]:
            check(data.get("confirm") == "核对后启用", "开启自动签收请输入“核对后启用”")
        if "routeSettings" in data:
            save_route_settings(cur, data["routeSettings"])
        cur.execute("UPDATE driver_settings SET automatic=%s WHERE id=1", (auto,))
        if not auto:
            cur.execute("UPDATE driver_proofs SET state='pilot' WHERE state='ready'")
        event(cur, actor, op, detail="正常单自动提交" if auto else "办公室签收")
        return {}
    no = data.get("no")
    if op == "assign" and did:
        _driver(cur, did)
    row = current(cur, no, data.get("version"))
    check(row["signClass"] != "pickup", "自提运单仅可查看")
    check(not row["abnormalSign"], "融辉异常签收仅可查看，请办公室核实")
    if op == "handover":
        driver_handover.decide(cur, row, data, actor)
        return {}
    if row["handover"] or (row["driverId"] and row["claimedDay"] != str(dt.datetime.now(ZONE).date())):
        check(op in ("match", "verify", "checked", "location"), "跨天运单请在跨天待核中处理")
    if op == "review-sign":
        return _review_sign(cur, row, data, actor)
    if op == "match":
        pid = _id(data.get("proofId"))
        cur.execute(
            "SELECT driver_id,sign_image FROM driver_proofs WHERE id=%s AND state='unmatched' FOR UPDATE", (pid,)
        )
        proof = cur.fetchone()
        check(
            proof and proof["driver_id"] == row["driverId"] and ready_to_deliver(row) and not row["issue"] and not row["proof"],
            "只能关联该司机本人已到齐、未签收的运单",
        )
        _, codes = _jpeg("data:image/jpeg;base64," + base64.b64encode(proof["sign_image"]).decode())
        proof_identity(no, row["receiptCode"], codes)
        cur.execute(
            """UPDATE driver_proofs SET tracking_number=%s,revision=%s,state='review',
            reason='人工认单，请核对签收及回单' WHERE id=%s""",
            (no, row["version"], pid),
        )
        cur.execute("UPDATE driver_tasks SET proof_id=%s WHERE tracking_number=%s", (pid, no))
        if row["handover"]:
            cur.execute("""UPDATE driver_tasks SET handover='delivered',handover_reason='已人工认单，请核实签收'
                           WHERE tracking_number=%s""", (no,))
    elif op == "assign":
        check(not row.get("scanClaim") or (row["published"] and not row["arrivalReview"]),
              "提前接单尚未核对完毕，请先处理到货差异并同步应签")
        if not did:
            check(row["dispatchable"], "该票不在本次可派送清单，不能撤销分配")
        check(not row["later"] and not row["retakeReason"], "已标记送达的运单不能改派")
        assign(cur, row, did or None)
    elif op == "resolve":
        ensure_not_publishing(cur, no)
        check(not row["proof"])
        cur.execute("UPDATE driver_tasks SET issue='' WHERE tracking_number=%s", (no,))
    elif op == "location":
        lng, lat = float(data["lng"]), float(data["lat"])
        check(
            math.isfinite(lng)
            and math.isfinite(lat)
            and 73 < lng < 136
            and 3 < lat < 54
            and row["address"] != "地址待核",
            "请输入有效的高德经纬度",
        )
        cur.execute(
            "UPDATE driver_tasks SET location=%s WHERE tracking_number=%s",
            (json.dumps({"address": row["address"], "lng": lng, "lat": lat}), no),
        )
    elif op in ("checked", "retake", "verify"):
        check(
            row["proofId"]
            and row["proofId"] == data.get("proofId")
            and row["proofState"] not in ("sending", "ready", "signed")
        )
        if op == "retake":
            check(not row["signed"] and row["proofState"] in ("pilot", "review", "checked"), "请先核对融辉结果")
            reason = data.get("reason", "")
            check(isinstance(reason, str) and len(reason) <= 100, "重拍原因请保持在 100 字内")
            cur.execute(
                """UPDATE driver_tasks SET proof_id=NULL,estimate=NULL,calculated_at=NULL,
                   delivery_progress='',seen_at=NULL,revision=revision+1 WHERE tracking_number=%s""",
                (no,),
            )
            state = "retake"
        else:
            state = "checked" if op == "checked" else "verify"
            if op == "checked":
                check(row["proofState"] == "pilot", "请先核对正常试跑单")
        cur.execute(
            "UPDATE driver_proofs SET state=%s WHERE id=%s AND state=%s", (state, row["proofId"], row["proofState"])
        )
        check(cur.rowcount == 1)
    else:
        raise DriverError("不支持此操作")
    event(
        cur,
        actor,
        op,
        no,
        reason.strip() if op == "retake" else did or ("人工认单" if op == "match" else ""),
        driver=did if op == "assign" else row["driverId"],
        revision=row["version"] + 1 if op in ("assign", "retake") else row["version"],
    )
    return {}


def _desk_proof_photo(app, handler, op):
    kind, pid = op.split("/", 1)
    pid = _id(pid)
    # Select only the requested photograph, and invalidate links after retakes or reassignment.
    column, label = ("receipt_image", "回单") if kind.startswith("receipt-") else ("sign_image", "签收联")
    with app.repository.connect() as con, con.cursor() as cur:
        cur.execute(
            f"""SELECT p.{column} FROM driver_proofs p JOIN driver_tasks t
               ON t.tracking_number=p.tracking_number AND t.proof_id=p.id
               AND t.driver_id=p.driver_id AND t.revision=p.revision
               WHERE p.id=%s AND p.state NOT IN ('retake','unmatched')""",
            (pid,),
        )
        row = cur.fetchone()
    if not row or row[column] is None:
        return app._send_json(handler, 404, {"error": f"未找到{label}，请刷新运单"})
    raw = row[column]
    error = f"{label}图片无法读取，请核对原图"
    check(raw and len(raw) <= MAX_PHOTO, error)
    try:
        with Image.open(io.BytesIO(raw), formats=["JPEG"]) as image:
            check(max(image.size) <= 2400, error)
            if kind.endswith("-thumb"):
                image.thumbnail((160, 160), Image.Resampling.LANCZOS)
                preview = io.BytesIO()
                ImageOps.exif_transpose(image).convert("RGB").save(preview, "JPEG", quality=85)
                raw = preview.getvalue()
            else:
                image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise DriverError(error) from exc
    return app._send_bytes(
        handler, 200, raw, "image/jpeg", cache_control="no-store",
        extra_headers={"Cross-Origin-Resource-Policy": "same-origin"},
    )


def _printer_request(app, handler, op, data, user):
    check(isinstance(data, dict), "打印设置参数有误")
    if op in ("printer-test", "printer-save"):
        request_id = handler.headers.get("X-Browser-Request-UUID")
        if op == "printer-save":
            check("requestId" not in data, "保存请求编号重复")
            data = dict(data, requestId=request_id)
        else:
            check(data.get("requestId") == request_id, "测试打印编号不一致")
    validate_request(op, data)
    principal = app._mysql_console_principal(user)
    check(principal and "super_admin" in principal["roles"], "请使用超级管理员账号重新登录")
    reply = app._agent_request(
        "POST", f"/internal/v1/admin/driver-printer/{op}", payload=data,
        console_principal=principal, timeout=32,
    )
    if not reply.get("ok") or not isinstance(reply.get("data"), dict):
        if reply.get("error_code") == "DRIVER_PRINTER":
            raise DriverError(reply["error"])
        if op == "printer-test":
            raise DriverError("未收到测试打印确认，请先核对出纸，未自动重试")
        if op == "printer-save":
            raise DriverError("未收到打印设置保存确认，请重新读取核对")
        raise DriverError("暂时无法读取门店打印服务，请检查后台连接")
    return reply["data"]


def handle(app, handler, path, *, public=False):
    post = handler.command == "POST"
    op = path[len(PUBLIC) :] if public else path[len(DESK) :].strip("/")
    try:
        if public:
            check(post and op in ACTIONS and not handler.headers.get("Origin"), "只接受司机端请求")
        else:
            user = current_admin_user() or {}
            if not user.get("id") or user.get("is_legacy_basic_auth"):
                app._send_json(handler, 403, {"error": "请用后台账号登录"})
                return
            superuser = app._is_super_admin_user(user)
            edit = superuser or "driver.delivery:operate" in user.get("access_permissions", ())
            can_publish = superuser or (edit and "customer_service:operate" in user.get("access_permissions", ()))
            if op.startswith(("sign-thumb/", "sign-photo/", "receipt-thumb/", "receipt-photo/")):
                if handler.command != "GET":
                    return app._send_json(handler, 405, {"error": "只支持读取签收联或回单"})
                if not edit and "driver.delivery:view" not in user.get("access_permissions", ()):
                    return app._send_json(handler, 403, {"error": "需要司机派送查看权限"})
                return _desk_proof_photo(app, handler, op)
            if post and (not app._require_same_origin_write(handler)):
                return
            check(not post or edit, "没有派送操作权限")
        if post:
            size = int(handler.headers.get("Content-Length", 0))
            check(
                0
                < size
                <= (
                    12_000_000
                    if op == "proof"
                    else 5_500_000
                    if op in ("contact", "apply-fee")
                    else 4_000_000
                    if op == "recognize"
                    else 512 * 1024
                    if op in ("route", "list")
                    else 32768
                )
                and handler.headers.get("Content-Type", "").split(";")[0] == "application/json",
                "请求格式或大小不符",
            )
            data = app._parse_json_body(handler)
            if not public and op in PRINTER_ACTIONS:
                if not superuser:
                    return app._send_json(handler, 403, {"error": "仅超级管理员可管理门店打印"})
                result = _printer_request(app, handler, op, data, user)
                return app._send_json(handler, 200, result)
            if public and op in UPDATE_ACTIONS:
                # The device lock must be released before filesystem access and APK transfer.
                with app.repository.connect() as con, con.cursor() as cur:
                    _login(cur, op, data, handler.headers.get("Authorization", ""))
                return serve_update(app, handler, op, data)
        if not post and not op:
            page = app.template_env.get_template("driver_delivery.html")
            app._send_html(handler, page.render(app_title=app.settings.app_title, can_edit=edit, superuser=superuser, can_publish=can_publish))
            return
        live_scan = None
        if post and ((public and driver_scan.needs_read(op, data)) or (not public and op == driver_scan.RECHECK)):
            # No device or assignment lock is held while waiting for the live TMS reads.
            with app.repository.connect() as con, con.cursor() as cur:
                did = _login(cur, op, data, handler.headers.get("Authorization", ""))["id"] if public else None
                permit, number = driver_scan.prepare(cur, op, data, did)
            live = driver_scan.read(app, permit, number)
            if not public:
                with app.repository.connect() as con, con.cursor() as cur:
                    result = driver_scan.office(cur, f"admin:{user['id']}", op, data, live, permit=permit)
                return app._send_json(handler, 200, result)
            live_scan = (did, live)
        with app.repository.connect() as con, con.cursor() as cur:
            if public:
                result = mobile(
                    cur, op, data, handler.headers.get("Authorization", ""), config=app.settings,
                    defer_route=True, route_connection=partial(_route_cursor, app.repository), live_scan=live_scan,
                    supports_future=handler.headers.get("X-Boyi-Pool-Protocol") == "2",
                )
            elif post:
                result = admin(cur, op, data, f"admin:{user['id']}", superuser, can_publish=can_publish)
            elif op == "data":
                result = dashboard(cur)
            elif op.startswith("statement/"):
                check(superuser or "finance:view" in user.get("access_permissions", ()), "需要财务查看权限")
                from shared.driver_account import statement

                result = statement(cur, int(op.split("/")[1]))
            elif op == "history":
                from urllib.parse import parse_qs, urlparse

                no = parse_qs(urlparse(handler.path).query).get("no", [""])[0]
                result = history(cur, no)
            elif op.startswith("contact-image/"):
                cur.execute(
                    """SELECT i.jpeg FROM driver_event_images i JOIN driver_events e ON e.id=i.event_id
                    WHERE i.event_id=%s AND e.action='contact'""",
                    (int(op.split("/")[1]),),
                )
                attached = cur.fetchone()
                check(attached, "没有这张通话截图")
                result = {"image": "data:image/jpeg;base64," + base64.b64encode(attached["jpeg"]).decode()}
            elif op.startswith("proof/"):
                pid = _id(op.split("/", 1)[1])
                cur.execute("SELECT sign_image,receipt_image FROM driver_proofs WHERE id=%s", (pid,))
                images = cur.fetchone()
                check(images, "没有这组照片")
                originals = (images["sign_image"], images["receipt_image"])
                result = {
                    "images": ["data:image/jpeg;base64," + base64.b64encode(raw).decode() for raw in originals if raw],
                    "photoVersion": _photo_version(pid, originals),
                }
            else:
                raise DriverError("页面不存在")
        if public and op == "print" and "error" not in result:
            # Notify only after commit. The 3-second scheduler remains authoritative
            # if a slot switch or timeout prevents this latency optimization.
            try:
                app._agent_request("POST", "/internal/v1/driver/print-ready", payload={}, timeout=0.4)
            except Exception:
                pass  # Never turn a committed print into a retryable phone error.
        if public and op == "route":
            # GPS conversion, driving queries and route optimization must not hold the device row lock.
            result = result()
        app._send_json(handler, 200, result)
    except Unbound as exc:
        app._send_json(handler, 401, {"error": str(exc)})
    except DriverError as exc:
        app._send_json(handler, 409, {"error": str(exc), "code": exc.code})
    except (ValueError, KeyError, TypeError, IntegrityError):
        app._send_json(handler, 400, {"error": "输入有误或单据重复，请同步核对"})
    except Exception:
        app._send_json(handler, 503, {"error": "派送服务暂不可用，请稍后同步核对"})
