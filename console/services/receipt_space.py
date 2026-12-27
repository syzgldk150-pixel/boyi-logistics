"""Authenticated per-link galleries. No public tokens, codes or NAS paths in responses."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
from http import HTTPStatus
import json

from console.services import document_upload as files
from shared import receipt_share as rules, receipt_share_repository as repo, receipt_share_space as space
from shared.receipt_nas_store import NasStoreError
from shared.receipt_upload import ImageRejected, normalize_image


def _id(value):
    raw = str(value or "")
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 18 or int(raw) < 1:
        raise rules.ReceiptShareError("请选择有效的记录。")
    return int(raw)


def _param(query, key):
    return (query.get(key) or [""])[0].strip()


def _date(value):
    if not value:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise rules.ReceiptShareError("请输入有效日期。") from None


def _require_share(connection, share_id, *, lock=False):
    share = repo.get_share(connection, share_id, for_update=lock)
    if not share:
        raise repo.ShareConflict("这条链接不存在。")
    return share


def _check_write(share, version):
    if not space.active(share, datetime.now()):
        raise repo.ShareConflict("链接或客户未生效，仅可查看。")
    if type(version) is not int or share["record_version"] != version:
        raise repo.ShareConflict("链接已变更，请重新打开共享空间核对。")


def _orders(connection, share, query):
    keyword = _param(query, "q")
    if len(keyword) > 128:
        raise rules.ReceiptShareError("运单号过长。")
    platform = _param(query, "platform")
    if platform:
        rows = [space.verified_waybill(connection, share, platform, keyword)]
    else:
        rows = repo.matching_waybills(connection, share, keyword=keyword, limit=space.MATCH_LIMIT)
        rows = space.eligible(connection, share, rows)
    states = repo.waybill_states(connection, [space.photo_key(r) for r in rows[:30] if space.can_fetch(r)])
    result = []
    for row in rows[:30]:
        state = states.get(space.photo_key(row))
        if not row["photo_platform"]:
            status = "未绑定平台"
        elif not space.can_fetch(row):
            status = "尚未签收"
        elif not state:
            status = "尚未取图"
        elif state["last_error"]:
            status = "取图失败"
        else:
            status = f'签收图 {state["sign_count"]} 张 · 回单图 {state["receipt_count"]} 张'
        missing = not state or state["last_error"] or any(
            not state[k + "_count"] for k in space.PHOTO_KINDS if k in share["image_types"])
        result.append({"platform": row["platform"], "waybill_no": row["waybill_no"], "day": row["open_day"],
                       "status": status, "can_recheck": bool(missing and space.can_fetch(row) and
                                                             set(share["image_types"]).intersection(space.PHOTO_KINDS))})
    return {"orders": result, "more": len(rows) > 30}


def _gallery(connection, share, query):
    kind = _param(query, "kind")
    if kind and kind not in share["image_types"]:
        raise rules.ReceiptShareError("图片类型不在本链接范围。")
    start, end = _date(_param(query, "from")), _date(_param(query, "to"))
    if start and end and start > end:
        raise rules.ReceiptShareError("开始日期不能晚于结束日期。")
    page = _id(_param(query, "page") or "1")
    if page > 100000:
        raise rules.ReceiptShareError("页码超出范围。")
    hidden = _param(query, "tab") == "removed"
    total, items = repo.space_items(connection, share["id"], hidden=hidden,
                                   kinds=[kind] if kind else share["image_types"],
                                   keyword=_param(query, "q")[:128], date_from=start, date_to=end,
                                   limit=24, offset=(page - 1) * 24)
    for row in items:
        row["doc_date"] = str(row["doc_date"] or "")[:10]
    if _param(query, "brief") == "1":
        stats = repo.visibility_counts(connection, share["id"])
    else:
        _, stats = space.snapshot(connection, share, diagnose=True)
        if share["scope"] == "by_date":
            all_days = repo.matching_waybills(connection, dict(share, scope="all"), limit=space.MATCH_LIMIT + 1)
            stats["outside_date"] = None if len(all_days) > space.MATCH_LIMIT else len(all_days) - stats["matched"]
    return {"stats": stats, "page": page, "total": total, "items": items, "record_version": share["record_version"],
            "active": space.active(share, datetime.now()), "refresh_state": share["refresh_state"],
            "refresh_message": share["refresh_message"], "last_refreshed": str(share["last_refreshed_at"] or "")[:19],
            "scope": share["scope"], "date_from": str(share["date_from"] or ""), "date_to": str(share["date_to"] or "")}


def _stage_upload(app, share_id, body, payload):
    with app.repository.connect() as connection:
        share = _require_share(connection, share_id, lock=True)
        _check_write(share, body.get("record_version"))
        waybill = space.verified_waybill(connection, share, body.get("platform"), body.get("waybill_no"))
        if body.get("kind") not in share["image_types"]:
            raise rules.ReceiptShareError("所选图片类型不在本链接范围。")
    try:
        content, mime, suffix = normalize_image(payload, upload=True)
    except ImageRejected:
        raise rules.ReceiptShareError("请选择可读取的 JPG 或 PNG 图片。") from None
    digest = hashlib.sha256(content).hexdigest()
    key = hashlib.sha256(f'{share_id}:{waybill["platform"]}:{digest}'.encode()).hexdigest()
    path = f'manual/{share_id}/{digest[:2]}/{digest}.{suffix}'
    files.save_checked(app._receipt_store(), path, content, digest)
    return dict(content_sha256=digest, nas_path=path, source_key=key, mime_type=mime, file_size=len(content),
                platform=waybill["platform"], waybill_no=waybill["waybill_no"], kind=body["kind"])


def _change(connection, share, action, body, staged, actor_id, request_id, fingerprint):
    share_id = share["id"]
    if action in {"hide", "restore"}:
        row = repo.override_image(connection, share_id, _id(body.get("image_id")), hidden=action == "restore")
        if not row:
            raise repo.ShareConflict("这张图片不在所选范围，请重新核对。")
        if action == "restore":
            waybill = space.verified_waybill(connection, share, row["platform"], row["waybill_no"])
            if row["kind"] not in share["image_types"] or (not row["is_upload"] and not space.can_fetch(waybill)):
                raise rules.ReceiptShareError("原单已不符合共享范围，不能恢复。")
    else:
        waybill = space.verified_waybill(connection, share, body.get("platform"), body.get("waybill_no"))
        if action == "recheck":
            if not space.can_fetch(waybill) or not set(share["image_types"]).intersection(space.PHOTO_KINDS):
                raise rules.ReceiptShareError("该单当前不能自动取图。")
            key = space.photo_key(waybill)
            state = repo.waybill_states(connection, [key]).get(key)
            if state and not state["last_error"] and all(state[k + "_count"] for k in space.PHOTO_KINDS
                                                         if k in share["image_types"]):
                raise rules.ReceiptShareError("该单所选平台图片均已有归档。")
            repo.queue_recheck(connection, share_id, *space.identity(waybill), request_id, datetime.now())
            return {"platform": waybill["platform"], "waybill_no": waybill["waybill_no"]}
        if (not staged or staged["kind"] not in share["image_types"] or
                space.identity(waybill) != space.identity(staged)):
            raise rules.ReceiptShareError("请重新选择运单与图片类型。")
        row = dict(staged, doc_date=waybill["open_day"] or None, seq=1)
        # Keep private content outside all platform auto-fetch keys, including older refresh workers.
        repo.insert_image(connection, **dict(row, platform="manual"))
        row["image_id"] = repo.upload_id(connection, "manual", row["waybill_no"], row["kind"], row["source_key"])
        row["shipment_no"] = waybill["shipment_no"]
        if repo.override_image(connection, share_id, row["image_id"], hidden=True):
            raise repo.ShareConflict("该图已移出，请从「已移出」恢复。")
        if repo.override_image(connection, share_id, row["image_id"], hidden=False):
            raise repo.ShareConflict("此图已在共享中，无需重复上传。")
    repo.save_override(connection, share_id, row, upload=action == "upload", hidden=action == "hide",
                       actor_id=actor_id, request_id=request_id, request_sha256=fingerprint)
    count = space.rebuild(connection, share)
    if action != "hide" and not repo.override_image(connection, share_id, row["image_id"], hidden=False):
        raise repo.ShareConflict("原件已不符合最新范围或已被移出，未发布图片。")
    return {"image_id": row["image_id"], "visible": count}


class ReceiptSpaceMixin:
    @staticmethod
    def _receipt_store():
        return files.archive_store(finance=False)

    def _handle_receipt_share_space(self, handler, query):
        if self._share_admin(handler) is None:
            return

        def work():
            with self.repository.connect() as connection:
                share = _require_share(connection, _id(_param(query, "id")))
                if _param(query, "view") == "orders":
                    return _orders(connection, share, query)
                return _gallery(connection, share, query)
        self._share_run(handler, work)

    def _handle_receipt_share_image(self, handler, query):
        if self._share_admin(handler) is None:
            return
        try:
            sid, image_id = _id(_param(query, "id")), _id(_param(query, "image"))
            with self.repository.connect() as connection:
                _require_share(connection, sid)
                row = repo.override_image(connection, sid, image_id, hidden=_param(query, "tab") == "removed")
                if not row:
                    raise rules.ReceiptShareError("无权查看或图片已移出。")
            content = files.read_checked(self._receipt_store(), row["nas_path"], row["content_sha256"], row["file_size"])
            mime = row["mime_type"]
            if mime not in ("image/jpeg", "image/png"):
                raise rules.ReceiptShareError("不支持的图片格式。")
            if _param(query, "thumb") == "1":
                from console.receipt_share_server import make_thumbnail
                content, mime = make_thumbnail(content), "image/jpeg"
            self._send_bytes(handler, HTTPStatus.OK, content, mime, cache_control="private, no-store",
                             extra_headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})
        except (rules.ReceiptShareError, repo.ShareConflict):
            self._share_error(handler, HTTPStatus.NOT_FOUND, "SHARE_NO_IMAGE", "无权查看或图片已移出。")
        except (NasStoreError, OSError, ValueError):
            self._share_error(handler, HTTPStatus.SERVICE_UNAVAILABLE, "SHARE_READ_FAILURE", "图片读取或校验失败。")

    def _change_receipt_space(self, handler, share_id, action):
        user = self._share_admin(handler)
        if user is None:
            return
        if not (self._is_super_admin_user(user) or "receipt.share:operate" in (user.get("access_permissions") or ())):
            handler.close_connection = True
            self._share_error(handler, HTTPStatus.FORBIDDEN, "SHARE_ACCESS", "没有修改共享内容的权限。")
            return
        data = None
        if action == "upload":
            if not self._require_same_origin_write(handler):
                return
            try:
                body, data, request_id = files.read_upload(self, handler)
            except files.UploadError as exc:
                self._share_error(handler, HTTPStatus.BAD_REQUEST, "SHARE_FILE", str(exc))
                return
        else:
            parsed = self._share_write_body(handler)
            if parsed is None:
                return
            body, user, request_id = parsed

        def work():
            actor_id, actor_name = self._share_actor(user)
            # The same browser request id must never acknowledge another file, waybill or action.
            try:
                request = json.dumps([action, body], sort_keys=True, allow_nan=False, separators=(",", ":"))
            except (ValueError, RecursionError):
                raise rules.ReceiptShareError("请求内容无效。") from None
            digest = hashlib.sha256(request.encode() + b"\0")
            if data:
                digest.update(data)
            fingerprint = digest.hexdigest()

            def replay(connection):
                previous = repo.override_request(connection, share_id, request_id)
                if not previous:
                    return None
                if actor_id != previous["actor_id"] or fingerprint != previous["request_sha256"]:
                    raise repo.ShareConflict("操作标识已用于其他请求，请核对后重试。")
                return {"image_id": previous["image_id"], "replayed": True, "record_version": body["record_version"] + 1}

            staged = None
            if data:
                with self.repository.connect() as connection:
                    if previous := replay(connection):
                        return previous
                staged = _stage_upload(self, share_id, body, data)
            with self.repository.connect() as connection:
                share = _require_share(connection, share_id, lock=True)
                if previous := replay(connection):
                    return previous
                _check_write(share, body.get("record_version"))
                detail = _change(connection, share, action, body, staged, actor_id, request_id, fingerprint)
                if action == "recheck":
                    repo.set_progress(connection, share_id, "queued", "已提交单票补查")
                repo.advance_version(connection, share_id)
                repo.add_event(connection, share_id=share_id, customer_id=share["customer_id"], action=action,
                               actor_id=actor_id, actor_name=actor_name, detail=detail)
            if action == "recheck":
                detail["accepted"] = self._request_receipt_share_refresh(handler, share_id)
            return {**detail, "record_version": share["record_version"] + 1}
        self._share_run(handler, work)
