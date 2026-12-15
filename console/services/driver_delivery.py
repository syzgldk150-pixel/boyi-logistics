"""Paired Android devices and the signed-in delivery desk have distinct principals."""

import base64
import datetime as dt
import io
import json
import math
import re
import secrets

from PIL import Image
from pymysql.err import IntegrityError

from console.app_support import current_admin_user, hash_admin_password, verify_admin_password
from shared.driver_dispatch import (
    BUSY,
    ISSUES,
    ZONE,
    DriverError,
    Unbound,
    assign,
    check,
    complete,
    current,
    digest,
    event,
    rows,
    settings,
)
from shared.waybill_codes import main_tracking_from_scan_code

PUBLIC = "/api/driver/v1/"
DESK = "/dispatch/drivers"
ACTIONS = {
    "recognize",
    "logout",
    "claim",
    "print",
    "list",
    "pair",
    "release",
    "proof",
    "issue",
    "login",
    "route",
    "account",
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


def _jpeg(data):
    check(isinstance(data, str) and data.startswith("data:image/jpeg;base64,"), "请拍摄清晰的照片")
    try:
        raw = base64.b64decode(data.split(",", 1)[1], validate=True)
        check(0 < len(raw) <= MAX_PHOTO, "单张照片超过 4 MB，请重拍")
        with Image.open(io.BytesIO(raw)) as image:
            check(image.format == "JPEG" and min(image.size) >= 320 and max(image.size) <= 2400, "请拍全纸张后重试")
            image.load()
            gray = image.convert("L")
            lo, hi = gray.getextrema()
            check(hi - lo >= 55, "照片太暗或模糊，请重拍")
            import zxingcpp

            codes = {
                code.text.strip().upper()
                for code in zxingcpp.read_barcodes(gray)
                if code.format in (zxingcpp.BarcodeFormat.Code128, zxingcpp.BarcodeFormat.Code39)
            }
    except DriverError:
        raise
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise DriverError("照片不清晰或格式不正确，请重拍") from exc
    return raw, codes


def _proof(cur, driver, data):
    pid = _id(data.get("id"))
    no = data.get("no")
    sign, codes = _jpeg(data.get("sign"))
    second, other = _jpeg(data["receipt"]) if data.get("receipt") else (None, set())
    a, b = digest(sign), digest(second) if second else None
    check(a != b, "回单与签收照相同，请重新拍摄")
    cur.execute("SELECT * FROM driver_proofs WHERE id=%s FOR UPDATE", (pid,))
    prior = cur.fetchone()
    if prior:
        check(
            (
                prior["tracking_number"],
                prior["driver_id"],
                prior["sign_digest"],
                prior["receipt_digest"],
                prior["revision"],
            )
            == (no, driver, a, b, data.get("version")),
            "照片编号已被使用",
        )
        return {"id": pid}
    if no == "" and data.get("version") == 0:
        owned = [r for r in rows(cur, driver) if r["owner"] and complete(r) and not r["proof"]]
        check(owned and second is None, "没有可核对的待送单")
        cur.execute("SELECT COUNT(*) n FROM driver_proofs WHERE driver_id=%s AND state='unmatched'", (driver,))
        check(cur.fetchone()["n"] < len(owned), "待认单照片已达到待送票数，请办公室核对")
        cur.execute(
            """INSERT INTO driver_proofs
            (id,tracking_number,driver_id,revision,sign_image,sign_digest,verified_code,state,reason)
            VALUES(%s,'',%s,0,%s,%s,0,'unmatched','待人工认单')""",
            (pid, driver, sign, a),
        )
        return {"id": pid, "state": "unmatched"}
    row = current(cur, no, data.get("version"), driver)
    check(complete(row) and not row["proof"] and not row["issue"], "运单已变化，照片保留在手机，请联系办公室")
    check(row["receipt"] is not True or second, "这票还需要一张回单")
    normalized = {main_tracking_from_scan_code(c, {no}) for c in codes}
    other_mains = {
        main_tracking_from_scan_code(c, {no})
        for c in other
        if re.fullmatch(r"(?:R\d{11}|RC\d{10}|200\d{7})(?:\d{4})?", c)
    }
    check(not normalized - {no, None} and not other_mains - {no, None}, "照片条码与运单不符，请核实后重拍")
    verified = normalized == {no}
    cur.execute(
        """SELECT id FROM driver_proofs WHERE sign_digest IN (%s,%s) OR receipt_digest IN (%s,%s) LIMIT 1""",
        (a, b, a, b),
    )
    check(not cur.fetchone(), "照片已用于另一票，请联系办公室")
    reasons = []
    if not verified:
        reasons.append("条码待核")
    if data.get("handover") != "本人入户":
        reasons.append("交付情况待核")
    if row["receipt"] is None or bool(second) != row["receipt"]:
        reasons.append("回单要求待核")
    if row["partialClaim"]:
        reasons.append("曾未到齐")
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
    event(cur, f"driver:{driver}", "proof", no, state)
    return {"id": pid, "state": state}


def _change(cur, driver, action, data):
    orders = data.get("orders")
    check(
        isinstance(orders, list)
        and 1 <= len(orders) <= 50
        and all(isinstance(o, dict) and isinstance(o.get("no"), str) for o in orders),
        "请选择 1 至 50 票",
    )
    check(len({o["no"] for o in orders}) == len(orders), "同一票不能重复选择")
    actor = f"driver:{driver}"
    for order in sorted(orders, key=lambda x: x["no"]):
        no = order["no"]
        version = order.get("version")
        row = current(cur, no, version, None if action == "claim" else driver)
        check(not row["proof"], "已签收或已提交照片")
        if action == "claim":
            check(not row["driverId"], "已有人领取，请同步清单")
            check((row["arrived"] or 0) > 0, "到货件数待核")
            assign(cur, row, driver)
        elif action == "release":
            assign(cur, row, None)
        elif action == "issue":
            reason = data.get("reason")
            check(reason in (*ISSUES, ""), "请选择异常原因")
            cur.execute("UPDATE driver_tasks SET issue=%s WHERE tracking_number=%s", (reason, no))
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
            check(not row["issue"] and row["print"] not in BUSY, "正在打印或有异常，请先核对")
            check(bool(row["print"]) == reprint, "请同步后使用补打，防止重复出纸")
            cur.execute(
                """INSERT INTO driver_print_jobs(request_id,tracking_number,driver_id,revision,reprint,state)
                           VALUES(%s,%s,%s,%s,%s,'waiting')""",
                (key, no, driver, version, reprint),
            )
            cur.execute("UPDATE driver_tasks SET print_state='waiting' WHERE tracking_number=%s", (no,))
        else:
            raise DriverError("不支持此操作")
        event(
            cur,
            actor,
            action,
            no,
            data.get("reason", "") if action == "issue" else "补打" if action == "print" and reprint else "",
        )


def mobile(cur, action, data, auth, *, config=None):
    driver = _login(cur, action, data, auth)
    if not driver:
        return {"error": "账号或密码错误，连续 5 次失败后请等 15 分钟"}
    did = driver["id"]
    profile = f"driver-v2-{did}"
    result = {"profile": profile, "name": driver["name"]}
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
    elif action == "account":
        from shared.driver_account import statement

        return statement(cur, did)
    elif action == "recognize":
        from console.ocr_providers import recognize_line_number

        raw, _ = _jpeg(data.get("crop"))
        detected = recognize_line_number(config, raw, delivery=True)
        eligible = {r["no"] for r in rows(cur, did) if r["owner"] and complete(r) and not r["proof"] and not r["issue"]}
        match = main_tracking_from_scan_code(detected, eligible)
        check(match in eligible, "未识别出本人待送单，可交办公室认单")
        return {"no": match}
    elif action == "proof":
        return _proof(cur, did, data)
    elif action == "route":
        from shared.driver_maps import road_order

        return road_order(rows(cur, did), data)
    elif action != "list":
        _change(cur, did, action, data)
    result["rows"] = rows(cur, did)
    if action == "print":
        result["message"] = "已登记打印任务，请在领取区查看进度并核对出纸"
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
    cur.execute(
        "SELECT MAX(completed_at) stamp FROM daily_sign_sync_runs WHERE status='success' AND r13_complete=1 AND degraded=0"
    )
    sign = cur.fetchone()["stamp"]
    return {
        "drivers": people,
        "inbox": inbox,
        "rows": rows(cur),
        "arrival": str(stamp or "尚无成功快照"),
        "r13": str(sign or "应签未同步"),
        **settings(cur),
    }


def _driver(cur, did):
    cur.execute("SELECT id FROM finance_delivery_drivers WHERE id=%s AND status='active' FOR UPDATE", (did,))
    check(cur.fetchone(), "请选择在用司机")


def admin(cur, op, data, actor, superuser):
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
        warning = data["warning"]
        auto = data["automatic"]
        check(type(warning) is int and 1 <= warning <= 1440 and type(auto) is bool, "提醒时间应为 1 至 1440 分钟")
        if auto and not settings(cur)["automatic"]:
            cur.execute("SELECT id FROM driver_events WHERE action='checked' LIMIT 1")
            check(cur.fetchone() and data.get("confirm") == "核对后启用", "请先完成试跑核对，再输入“核对后启用”")
        cur.execute("UPDATE driver_settings SET warning_minutes=%s,automatic=%s WHERE id=1", (warning, auto))
        if not auto:
            cur.execute("UPDATE driver_proofs SET state='pilot' WHERE state='ready'")
        event(cur, actor, op, detail=f"{warning}/{auto}")
        return {}
    no = data.get("no")
    if op == "assign" and did:
        _driver(cur, did)
    row = current(cur, no, data.get("version"))
    if op == "match":
        pid = _id(data.get("proofId"))
        cur.execute(
            "SELECT driver_id,sign_image FROM driver_proofs WHERE id=%s AND state='unmatched' FOR UPDATE", (pid,)
        )
        proof = cur.fetchone()
        check(
            proof and proof["driver_id"] == row["driverId"] and complete(row) and not row["issue"] and not row["proof"],
            "只能关联该司机本人已到齐、未签收的运单",
        )
        _, codes = _jpeg("data:image/jpeg;base64," + base64.b64encode(proof["sign_image"]).decode())
        check(not {main_tracking_from_scan_code(c, {no}) for c in codes} - {None, no}, "条码与认领单号不符，请核实")
        cur.execute(
            """UPDATE driver_proofs SET tracking_number=%s,revision=%s,state='review',
            reason='人工认单，请核对签收及回单' WHERE id=%s""",
            (no, row["version"], pid),
        )
        cur.execute("UPDATE driver_tasks SET proof_id=%s WHERE tracking_number=%s", (pid, no))
    elif op == "assign":
        assign(cur, row, did or None)
    elif op == "resolve":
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
            cur.execute(
                "UPDATE driver_tasks SET proof_id=NULL,estimate=NULL,calculated_at=NULL,revision=revision+1 WHERE tracking_number=%s",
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
    event(cur, actor, op, no, did or ("人工认单" if op == "match" else ""))
    return {}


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
            if post and (not app._require_same_origin_write(handler)):
                return
            check(not post or edit, "没有派送操作权限")
        if post:
            size = int(handler.headers.get("Content-Length", 0))
            check(
                0 < size <= (12_000_000 if op == "proof" else 4_000_000 if op == "recognize" else 32768)
                and handler.headers.get("Content-Type", "").split(";")[0] == "application/json",
                "请求格式或大小不符",
            )
            data = app._parse_json_body(handler)
        if not post and not op:
            page = app.template_env.get_template("driver_delivery.html")
            app._send_html(handler, page.render(app_title=app.settings.app_title, can_edit=edit, superuser=superuser))
            return
        with app.repository.connect() as con, con.cursor() as cur:
            if public:
                result = mobile(cur, op, data, handler.headers.get("Authorization", ""), config=app.settings)
            elif post:
                result = admin(cur, op, data, f"admin:{user['id']}", superuser)
            elif op == "data":
                result = dashboard(cur)
            elif op.startswith("statement/"):
                check(superuser or "finance:view" in user.get("access_permissions", ()), "需要财务查看权限")
                from shared.driver_account import statement

                result = statement(cur, int(op.split("/")[1]))
            elif op == "history":
                from urllib.parse import parse_qs, urlparse

                no = parse_qs(urlparse(handler.path).query).get("no", [""])[0]
                cur.execute(
                    """SELECT e.action,e.tracking_number,e.created_at,
                    CASE WHEN e.action='assign' THEN COALESCE(target.name,'退回公共待派') ELSE e.detail END detail,
                    COALESCE(f.name,e.actor) actor
                    FROM driver_events e LEFT JOIN finance_delivery_drivers f ON CONCAT('driver:',f.id)=BINARY e.actor
                    LEFT JOIN finance_delivery_drivers target ON CAST(target.id AS CHAR)=BINARY e.detail AND e.action='assign'
                    WHERE e.tracking_number IS NOT NULL AND (%s='' OR e.tracking_number=%s)
                    ORDER BY e.id DESC LIMIT 200""",
                    (no, no),
                )
                result = {"events": [dict(i, created_at=str(i["created_at"])) for i in cur.fetchall()]}
            elif op.startswith("proof/"):
                pid = _id(op.split("/", 1)[1])
                cur.execute("SELECT sign_image,receipt_image FROM driver_proofs WHERE id=%s", (pid,))
                images = cur.fetchone()
                check(images, "没有这组照片")
                result = {
                    "images": [
                        "data:image/jpeg;base64," + base64.b64encode(raw).decode() for raw in images.values() if raw
                    ]
                }
            else:
                raise DriverError("页面不存在")
        app._send_json(handler, 200, result)
    except Unbound as exc:
        app._send_json(handler, 401, {"error": str(exc)})
    except DriverError as exc:
        app._send_json(handler, 409, {"error": str(exc)})
    except (ValueError, KeyError, TypeError, IntegrityError):
        app._send_json(handler, 400, {"error": "输入有误或单据重复，请同步核对"})
    except Exception:
        app._send_json(handler, 503, {"error": "派送服务暂不可用，请稍后同步核对"})
