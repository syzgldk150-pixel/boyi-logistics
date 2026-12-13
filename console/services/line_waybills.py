"""Console-only line haul workflow. The paired phone never calls these routes."""

from __future__ import annotations

import base64
from http import HTTPStatus
from io import BytesIO
import json
import os
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.cell.cell import Cell

from console import line_waybills as lines
from console.app_support import current_admin_user
from console.line_camera import camera_request
from console.line_import import LineError, read_sheet
from console.line_scan import process, validate
from console.ocr_providers import recognize_line_number
from shared.receipt_nas_store import NasStoreError
from shared.receipt_share_settings import load_share_settings

ROOT = "/line-waybills"


def _store():
    # Treat the server and account as a unit. Never send a stored password to an overridden URL.
    keys = ("RECEIPT_NAS_URL", "RECEIPT_NAS_RW_USER", "RECEIPT_NAS_RW_PASS")
    settings = os.environ if any(k in os.environ for k in keys) else load_share_settings() or {}
    config = {key: settings.get(key) for key in keys}
    config["LINE_WAYBILL_NAS_FOLDER"] = os.environ.get("LINE_WAYBILL_NAS_FOLDER") or settings.get(
        "LINE_WAYBILL_NAS_FOLDER"
    )
    return lines.nas_store(config)


def _write(cur, action, data, actor):
    if action == "save":
        return {"id": lines.save(cur, data, actor)}
    if action == "import":
        rows = data.get("items")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 500 or any(not isinstance(r, dict) for r in rows):
            raise LineError("请勾选 1 到 500 票。")
        seen = set()
        for r in rows:
            number = lines.serial(r.get("own_no"))
            if number in seen:
                raise LineError("导入中有重复单号。")
            seen.add(number)
            lines.save(cur, {k: r[k] for k in (*lines.COLS, "own_no", "company") if k in r}, actor, merge=True)
        return {"count": len(rows)}
    raise LineError("未知操作。")


def _read(cur, action, data):
    if action == "list":
        return lines.listing(cur, data)
    if action == "contacts":
        cur.execute(
            f"SELECT {lines.CONTACT} FROM line_haul_contacts WHERE is_active=1 ORDER BY company_name,service_area,id"
        )
        return {"rows": list(cur.fetchall())}
    if action == "electronic":
        return {"row": lines.find_electronic(cur, data.get("boyi_no"))}
    if action == "history":
        cur.execute(
            "SELECT action,actor,created_at,snapshot FROM line_waybill_events WHERE line_id=%s ORDER BY id DESC",
            (int(data["id"]),),
        )
        rows = [lines.plain(row) for row in cur.fetchall()]
        for r in rows:
            r["snapshot"] = json.loads(r["snapshot"])
        return {"rows": rows}
    if action in ("daily", "daily.xlsx"):
        return lines.daily(cur, data.get("date"))
    raise LineError("未知查询。")


def _excel(summary):
    book = Workbook()
    sheet = book.active
    sheet.title = "专线已确认"
    sheet.append(
        [
            "开单日期",
            "运单号",
            "博益单号",
            "目的地",
            "件数",
            "付款方式",
            "总金额",
            "中转费",
            "中转公司",
            "单号",
            "到长沙日期",
            "业务编号",
        ]
    )
    for row in summary["rows"]:
        if not row["confirmed"]:
            continue
        values = []
        for key in (
            "open_date",
            "own_no",
            "boyi_no",
            "destination",
            "pieces",
            "payment",
            "revenue",
            "cost",
            "company",
            "downstream",
            "arrival",
            "id",
        ):
            v = row[key]
            if key in ("revenue", "cost"):
                v = Decimal(v)
            if isinstance(v, str):
                cell = Cell(sheet, value=v)
                cell.data_type = "s"
                v = cell
            values.append(v)
        sheet.append(values)
    if sheet.max_row == 1:
        raise LineError("该日暂无已确认收支的专线运单。")
    sheet.append(["合计", None, None, None, None, None, Decimal(summary["revenue"]), Decimal(summary["cost"])])
    for col in "ABCDEFGHIJKL":
        sheet.column_dimensions[col].width = 18
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def _file(form, key, limit):
    if key not in form or isinstance(form[key], list) or not form[key].filename:
        raise LineError("请选择有效文件。")
    content = form[key].file.read(limit + 1)
    if not 0 < len(content) <= limit:
        raise LineError("文件为空或过大。")
    return content


def _multipart(app, handler, action, actor):
    form = app._parse_multipart_form(handler)
    if action == "preview":
        rows = read_sheet(_file(form, "sheet", 8 * 1024**2), form.getfirst("open_date", ""))
        with app.repository.connect() as con, con.cursor() as cur:
            return {"rows": lines.preview(cur, rows)}
    if action == "recognize":
        crop = _file(form, "crop", 2 * 1024**2)
        validate(crop, crop=True)
        try:
            number = recognize_line_number(app.settings, crop)
        except Exception as exc:
            raise LineError("单号识别服务暂不可用，请手工填写。") from exc
        if not number:
            raise LineError("未能识别预印号，请手工填写或调整区域重试。")
        return {"own_no": number}
    raw = _file(form, "original", 15 * 1024**2)
    if action == "process":
        corners, scan = process(raw, json.loads(form.getfirst("points", "null")), int(form.getfirst("rotation", "0")))
        return {"points": corners, "scan": base64.b64encode(scan).decode() if scan else None}
    scan = _file(form, "scan", 15 * 1024**2)
    validate(raw)
    validate(scan)
    data = {key: form.getfirst(key, "") for key in ("own_no", "open_date", "id", "revision")}
    with app.repository.connect() as con, con.cursor() as cur:
        line_id = lines.enqueue(cur, data, raw, scan, actor)
    return {"id": line_id, "archived": lines.flush(app.repository, line_id, actor, _store)}


def dispatch(app, handler, path, query, *, write):
    user = current_admin_user() or {}
    if user.get("is_legacy_basic_auth") or not user.get("id"):
        app._send_json(handler, 403, {"ok": False, "message": "请使用后台账号重新登录。"})
        return
    operate = app._is_super_admin_user(user) or "line_waybills:operate" in user.get("access_permissions", ())
    if write and not operate:
        app._send_json(handler, 403, {"ok": False, "message": "没有专线操作权限。"})
        return
    action = path[len(ROOT) :].lstrip("/")
    params = {k: v[0] for k, v in query.items() if v}
    financial = app._is_super_admin_user(user) or "finance:operate" in user.get("access_permissions", ())
    try:
        if not write and action == "review":
            if not financial or not operate:
                app._send_json(handler, 403, {"ok": False, "message": "请使用拥有专线和财务操作权限的账号。"})
                return
            app._finance_run(handler, lambda: app._finance_ledger().line_day_review(params.get("date")))
            return
        if write and action in ("draft", "charges"):
            if not financial:
                app._send_json(handler, 403, {"ok": False, "message": "导入账簿需要财务操作权限。"})
                return
            parsed = app._finance_write_body(handler)
            if parsed:
                data, actor, request_id = parsed
                ledger = app._finance_ledger()
                method = ledger.import_line_ticket if action == "draft" else ledger.review_line_charges
                app._finance_run(handler, lambda: method(data, request_id=request_id, actor=actor))
            return
        if write:
            if action == "camera":
                camera_request(app, handler, owner=str(user["id"]))
                return
            if not app._require_same_origin_write(handler):
                return
            actor = f"{user['id']} · {user.get('display_name') or user.get('username') or '后台人员'}"
            size = int(handler.headers.get("Content-Length", "0"))
            if not 0 < size <= 32 * 1024**2:
                raise LineError("请求为空或超过 32 MB。")
            if action in ("preview", "process", "recognize", "archive"):
                if not handler.headers.get("Content-Type", "").startswith("multipart/form-data"):
                    raise LineError("请提交表单。")
                result = _multipart(app, handler, action, actor)
            else:
                if size > 2 * 1024**2:
                    raise LineError("请减少单次提交的票数。")
                data = app._parse_json_body(handler)
                if action == "retry":
                    result = {"archived": lines.flush(app.repository, int(data["id"]), actor, _store)}
                else:
                    with app.repository.connect() as con, con.cursor() as cur:
                        result = _write(cur, action, data, actor)
        elif not action:
            page = app.template_env.get_template("line_waybills.html")
            app._send_html(
                handler,
                page.render(
                    app_title=app.settings.app_title,
                    can_edit=operate,
                    can_import=operate and financial,
                    scanbot=os.getenv("LINE_SCANBOT_TRIAL") == "1",
                ),
            )
            return
        elif action == "accounts":
            if not financial or not operate:
                app._send_json(handler, 403, {"ok": False, "message": "没有财务操作权限。"})
                return
            with app.repository.connect() as con, con.cursor() as cur:
                cur.execute(
                    "SELECT code,name,account_type FROM finance_accounts WHERE is_active=1 AND is_group=0 ORDER BY code"
                )
                result = {"rows": list(cur.fetchall())}
        elif action == "image":
            image = lines.retrieve(app.repository, int(params["id"]), params["kind"], _store)
            app._send_bytes(
                handler,
                HTTPStatus.OK,
                image,
                "image/jpeg",
                cache_control="private, no-store",
                extra_headers={"X-Content-Type-Options": "nosniff"},
            )
            return
        else:
            with app.repository.connect() as con, con.cursor() as cur:
                result = _read(cur, action, params)
            if action == "daily.xlsx":
                app._send_bytes(
                    handler,
                    HTTPStatus.OK,
                    _excel(result),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    cache_control="no-store",
                    extra_headers={"Content-Disposition": f'attachment; filename="line-{result["date"]}.xlsx"'},
                )
                return
        app._send_json(handler, 200, {"ok": True, **result})
    except LineError as exc:
        app._send_json(handler, 400, {"ok": False, "message": str(exc)})
    except (TypeError, ValueError, KeyError, OverflowError):
        app._send_json(handler, 400, {"ok": False, "message": "请求参数不完整或格式有误，请核对。"})
    except NasStoreError:
        app._send_json(handler, 503, {"ok": False, "message": "无法读取 NAS 原件，请检查连接后重试。"})
    except Exception:
        app._send_json(handler, 503, {"ok": False, "message": "专线服务异常，操作结果未确认，请查询记录后再处理。"})
