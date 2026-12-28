"""Raw single-file transport and scoped WebRTC pairing for the finance scan inbox."""

from __future__ import annotations

import base64
import hashlib
from io import BytesIO
import json

from PIL import Image, ImageOps

from console.app_support import current_admin_user

from console.line_camera import camera_request
from console.services.document_upload import read_upload, UploadError, archive_store, read_checked, save_checked
from console.services.finance_documents import _access, _document_details, _file_name, _scan_path, send_file
from shared.finance import FinanceError, FinanceValidationError
from shared.receipt_nas_store import NasStoreError

GET = {"/finance/scans/inbox", "/finance/scans/documents", "/finance/scans/file"}
POST = {
    "/finance/scans/paper",
    "/finance/scans/upload",
    "/finance/scans/camera",
    "/finance/scans/arrange",
    "/finance/scans/file",
    "/finance/scans/discard",
    "/finance/scans/transfer",
}


def _upload(app, handler, ledger):
    try:
        meta, content, request_id = read_upload(app, handler)
    except UploadError as exc:
        raise FinanceValidationError(str(exc)) from None
    if set(meta) != {"file_name", "batch", "area", "position_no", "group_name"}:
        raise FinanceValidationError("请核对原件所属模块和分组。")
    ledger.check_scan_access(meta["area"])
    mime, pages = _document_details(content)
    digest = hashlib.sha256(content).hexdigest()
    path = _scan_path(ledger, digest, mime)
    data = dict(
        meta,
        pages=pages,
        content_sha256=digest,
        file_size=len(content),
        mime_type=mime,
        file_name=_file_name(meta["file_name"], mime),
        nas_path=path,
    )
    try:
        save_checked(archive_store(finance=True), path, content, digest)
    except NasStoreError:
        raise FinanceError(
            "SCAN_STORE_FAILED", "财务原件写入或回读校验失败，本页未接收，请重试。", http_status=502
        ) from None
    return ledger.stage_scan(data, actor=ledger.principal, request_id=request_id)


def _paper_image(ledger, page):
    mime = page["mime_type"]
    digest = page["content_sha256"]
    if mime not in ("image/jpeg", "image/png") or page["nas_path"] != _scan_path(ledger, digest, mime):
        raise FinanceValidationError("请选一张 JPG 或 PNG 手写单，PDF 可作为原件另行上传。")
    try:
        raw = read_checked(archive_store(finance=True), page["nas_path"], digest, page["file_size"])
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG")) as im:
            image = ImageOps.exif_transpose(im)
            if page.get("transform_json"):
                view = json.loads(page["transform_json"])
                x, y, x2, y2 = view["crop"]
                image = image.crop((x * image.width, y * image.height, x2 * image.width, y2 * image.height))
                image = image.rotate(-90 * view["turns"], expand=True)
            image.thumbnail((2200, 2200))
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=92)
            return base64.b64encode(output.getvalue()).decode("ascii")
    except (NasStoreError, OSError, ValueError):
        raise FinanceError("SCAN_READ_FAILED", "手写单原件读取或校验失败。", http_status=502) from None


def _recognize(app, handler, ledger, body, rid):
    user = getattr(handler, "current_admin_user", None) or current_admin_user() or {}
    principal = app._mysql_console_principal(user)
    if not principal:
        raise FinanceValidationError("请使用后台账号识别手写单。")
    ledger.check_scan_access("order")
    params = {}
    if body:
        if set(body) != {"id", "revision", "engine"} or body.get("engine") not in ("qwen", "paddle"):
            raise FinanceValidationError("请选择手写单和已配置的识别引擎。")
        page = ledger.scan_file("order", body["id"])
        if page["revision"] != body["revision"]:
            raise FinanceValidationError("文件已变化，请核对暂存区。")
        params = dict(engine=body["engine"], image=_paper_image(ledger, page))
    try:
        reply = app._agent_request(
            "POST",
            "/internal/v1/mcp/business/finance-paper-read",
            payload={"params": params, "request_id": rid, "timeout_sec": 75},
            timeout=80,
            console_principal=principal,
        )
    except Exception:
        reply = None
    if not isinstance(reply, dict) or reply.get("ok") is not True or not isinstance(reply.get("data"), dict):
        raise FinanceError("PAPER_READ_FAILED", "开单识别未完成。请核实引擎配置、原图和连接，也可手工录入。")
    if body:
        if ledger.scan_file("order", body["id"])["revision"] != body["revision"]:
            raise FinanceValidationError("识别期间原件已变化，请核对暂存区。")
        if not isinstance(reply["data"].get("fields"), dict):
            raise FinanceValidationError("识别未返回有效字段，请手工核实。")
    return reply["data"]


def dispatch(app, handler, path, query, ledger, *, write):
    op = path.rsplit("/", 1)[1]
    area = app._finance_query(query, "area")
    if write:
        if not _access(app, handler)[1]:
            raise FinanceError("FINANCE_FORBIDDEN", "没有财务原件操作权限。", http_status=403)
        if op == "camera":
            ledger.check_scan_access(area)
            camera_request(app, handler, owner=f"finance:{ledger.book_id}:{ledger.principal.actor_id}:{area}")
        elif op == "upload":
            if app._require_same_origin_write(handler):
                app._finance_run(handler, lambda: _upload(app, handler, ledger))
        else:
            parsed = app._finance_write_body(handler)
            if parsed:
                body, actor, rid = parsed
                if op == "paper":
                    app._finance_run(handler, lambda: _recognize(app, handler, ledger, body, rid))
                else:
                    app._finance_run(handler, lambda: ledger.manage_scans(op, body, actor=actor, request_id=rid))
        return True
    target = app._finance_query(query, "target")
    if op == "file":
        item = ledger.scan_file(area, app._finance_query(query, "id"), target=target or None)
        send_file(app, handler, ledger, item)
    elif op == "documents":
        app._finance_run(handler, lambda: ledger.scan_documents(area, target))
    else:
        app._finance_run(handler, lambda: ledger.scan_inbox(area))
    return True
