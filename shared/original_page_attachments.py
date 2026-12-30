"""Attachments the way the original pages take them (read-only capture 2026-11-27).

Pure rules, no I/O. The Console checks an upload against :data:`LIMITS` before sending it on;
the Agent uploads with the business account and turns the platform's answer into one
descriptor (:func:`ronghui_descriptor` / :func:`yunda_descriptor`); the processing actions turn
descriptors back into what each original page saves (:func:`ronghui_attachment_rows`,
:func:`yunda_file_arr`).

* 融辉 ``POST /file/upload?sysFileUploadId=ALL`` answers ``{success, data: [{fileName, fileSize,
  fileExt, fileDir}]}``; pages save ``FILE_PATH = "/unauth/download/" + fileDir`` with the
  uploader's site/name and ``FILE_TYPE`` from the extension (``isAssetTypeAnImage``).
* 韵达 ``issue/uploadImg.html`` answers ``{code: 1, path, oldName, newName}``; the reply page saves
  ``file_arr: [{new_name, old_name, file_path}]``; at most 3 files of 5MB, names of letters,
  digits, Chinese, ``-._`` only, listed extensions only.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Mapping, Sequence
from urllib.parse import unquote, urlsplit

from shared.receipt_image_sources import RONGHUI_PUBLIC_DOWNLOAD_HOST, RONGHUI_PUBLIC_DOWNLOAD_PREFIX

MB = 1024 * 1024
# 单次通过博益公网入口的文件上限（Nginx client_max_body_size 34m）。
TRANSPORT_MAX = 30 * MB
PROBLEM_IMAGE_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif"}
# (platform, purpose) -> (most files, largest file in bytes); from each original page's upload checks.
LIMITS: dict[tuple[str, str], tuple[int, int]] = {
    ("ronghui", "problem_publish"): (4, TRANSPORT_MAX),  # 问题件录入页的四个图片位
    ("ronghui", "work_order"): (9, 200 * MB),         # 工单 响应/完结/催工单/申诉
    ("ronghui", "complaint_reply"): (10, 20 * MB),    # 被投诉方“投诉回复-新增”
    ("ronghui", "appeal"): (20, 100 * MB),            # 申诉登记
    ("ronghui", "complaint_form"): (60, 30 * MB),     # 投诉登记：按附件科目上传，单次最多 5 个、单个 200MB（经公网 30MB）
    ("ronghui", "complaint_image"): (1, 30 * MB),     # 投诉方 提交申诉/提交材料：每格一张（/file/upload?sysFileUploadId=IMG）
    ("yunda", "problem_publish"): (6, 5 * MB),        # 原站问题件发布页的附件区
    ("yunda", "problem_reply"): (3, 5 * MB),          # 问题件 query/reply.html
    ("yunda", "transfer"): (1, 2 * MB),               # 调拨件异常登记：每格一张 jpg/png/jpeg（uploadAbnormalImage）
    ("yunda", "cssp_reply"): (3, 1 * MB),
    ("yunda", "arbitration_image"): (8, 10 * MB),     # 仲裁继续申报图片：jpg/gif/png，名称不超过 64 字（超 500KB 先压缩）
    ("yunda", "arbitration_video"): (3, 30 * MB),     # 仲裁继续申报视频：mp4/flv，单个 30M，最多三段
    ("yunda", "arbitration_audio"): (2, 10 * MB),     # 仲裁继续申报录音：mp3/m4a/wav，单个 10M，最多 2 条             # 快运工单“回复处理”：最多 3 张 jpg/png，超 1MB 先压缩
}
# 韵达快运工单回复与调拨件异常图片随处理动作一起提交给原平台：先在 Agent 暂存，处理时再发送。
STAGED_PURPOSES = {"cssp_reply": frozenset({"jpg", "png"}), "transfer": frozenset({"jpg", "png", "jpeg"}),
                   "arbitration_image": frozenset({"jpg", "gif", "png"}), "arbitration_video": frozenset({"mp4", "flv"}),
                   "arbitration_audio": frozenset({"mp3", "m4a", "wav"})}
STAGED_PATH = re.compile(r"^staged:[0-9a-f]{32}$")
YUNDA_EXTENSIONS = frozenset("jpg png gif bmp jpeg svg txt doc docx xls xlsx exe rar zip ppt pptx".split())
_YUNDA_NAME = re.compile(r"^[a-zA-Z0-9\-._一-龥]+$")
_RONGHUI_TYPES = (
    ((".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".psd", ".svg", ".tiff"), "图片"),
    ((".pdf",), "pdf"),
    ((".xls", ".csv", ".xlsx", ".doc", ".ppt"), "文件"),
    ((".txt",), "文本文件"),
    ((".rar", ".zip", ".7zip"), "压缩文件"),
)


class AttachmentError(ValueError):
    """The file or descriptor breaks an original-page rule; the message says which."""


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def check_upload(platform: str, purpose: str, file_name: str, size: int) -> None:
    """The checks the original page runs on one chosen file before uploading it."""
    limit = LIMITS.get((platform, purpose))
    if limit is None:
        raise AttachmentError("不支持的附件用途。")
    if not file_name or size <= 0:
        raise AttachmentError("附件文件为空。")
    if size > limit[1]:
        raise AttachmentError(f"单个文件最大{limit[1] // MB}Mb")
    if size > TRANSPORT_MAX:
        raise AttachmentError(f"博益目前只能传 {TRANSPORT_MAX // MB}MB 以内的附件，更大的请在原系统上传。")
    if purpose == "problem_publish":
        problem_image_type(file_name)
        if platform == "yunda" and not _YUNDA_NAME.fullmatch(file_name):
            raise AttachmentError("韵达图片文件名只能使用中文、字母、数字、点、连字符和下划线。")
    elif platform == "yunda" and purpose in STAGED_PURPOSES:
        if purpose.startswith("arbitration_") and len(file_name) > 64:
            raise AttachmentError("文件名称不能超过64个字符！")
        if file_name.rsplit(".", 1)[-1].lower() not in STAGED_PURPOSES[purpose] or "." not in file_name:
            raise AttachmentError("只能上传jpg/png文件")
    elif platform == "yunda":
        if not _YUNDA_NAME.match(file_name):
            raise AttachmentError("不支持文件名包含符号的文件")
        if file_name.rsplit(".", 1)[-1].lower() not in YUNDA_EXTENSIONS or "." not in file_name:
            raise AttachmentError("不支持该类型的文件")


def problem_image_type(name: str) -> str:
    stem, _, ext = name.rpartition(".")
    if (not stem or ext.lower() not in PROBLEM_IMAGE_TYPES or len(name) > 255
            or re.search(r"[/\\\x00-\x1f]", name)):
        raise AttachmentError("请选择 JPG、PNG 或 GIF 图片，并检查文件名。")
    return PROBLEM_IMAGE_TYPES[ext.lower()]


def problem_image_path(value: str) -> str:
    """Normalize the two forms of SAVE_POS returned by the Ronghui picture grid."""
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise AttachmentError("融辉图片路径无效。") from None
    path = unquote(parsed.path)
    if (not (value.startswith(RONGHUI_PUBLIC_DOWNLOAD_PREFIX)
             or value.startswith(f"https://{RONGHUI_PUBLIC_DOWNLOAD_HOST}{RONGHUI_PUBLIC_DOWNLOAD_PREFIX}"))
            or parsed.query or parsed.fragment or any(part in ("", ".", "..") for part in path.split("/")[1:])
            or re.search(r"[\\%?#\x00-\x1f]", path) or re.search(r"[\x00-\x1f]", value)):
        raise AttachmentError("融辉图片路径无效。")
    return parsed.path


def ronghui_problem_picture(bill_code: str, guid: str, path: str, filename: str,
                            created_at: str, login: Mapping[str, str]) -> dict[str, Any]:
    """问题件录入的 savePicScanData，OUT_GUID 来自本次已核实的问题件。"""
    return {
        "BILL_CODE": bill_code,
        "OUT_GUID": guid,
        "SAVE_POS": path,
        "FILE_NAME": filename,
        "PIC_TYPE": 3,
        "CREATE_DATE": created_at,
        "SCAN_SITE": login["site_name"],
        "SCAN_SITE_CODE": login["site_code"],
        "SCAN_MAN": login.get("user_name") or login["emp_name"],
        "SCAN_MAN_CODE": login.get("user_id") or login["emp_code"],
        "DATA_FROM": "K13",
    }


def ronghui_file_type(ext: str) -> str:
    ext = _text(ext).lower()
    ext = ext if ext.startswith(".") else f".{ext}"
    return next((label for exts, label in _RONGHUI_TYPES if ext in exts), "其它类型")


def ronghui_descriptor(result: Any) -> dict[str, Any]:
    """The upload answer as the attachment the pages keep (``FILE_PATH`` = /unauth/download/fileDir)."""
    data = result.get("data") if isinstance(result, Mapping) else None
    item = data[0] if isinstance(data, list) and data and isinstance(data[0], Mapping) else None
    if not isinstance(result, Mapping) or result.get("success") is not True or item is None or not _text(item.get("fileDir")):
        raise AttachmentError(_text(result.get("message") if isinstance(result, Mapping) else "") or "融辉附件上传未返回文件。")
    try:
        size_kb = int(round(float(item.get("fileSize") or 0) / 1024))
    except (TypeError, ValueError):
        size_kb = 0
    return {"platform": "ronghui", "file_name": _text(item.get("fileName")), "file_ext": _text(item.get("fileExt")),
            "file_size_kb": size_kb, "file_path": "/unauth/download/" + _text(item.get("fileDir")).lstrip("/")}


def yunda_descriptor(result: Any) -> dict[str, Any]:
    if not isinstance(result, Mapping) or str(result.get("code")) != "1" or not _text(result.get("path")):
        raise AttachmentError(_text(result.get("msg") if isinstance(result, Mapping) else "") or "韵达附件上传失败。")
    return {"platform": "yunda", "file_name": _text(result.get("oldName")), "old_name": _text(result.get("oldName")),
            "new_name": _text(result.get("newName")), "file_path": _text(result.get("path"))}


def attachments(value: Any, platform: str, purpose: str) -> list[dict[str, Any]]:
    """Descriptors sent back with an action: shape, platform and count as the page allows."""
    if value in (None, ""):
        return []
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise AttachmentError("附件格式不正确。")
    limit = LIMITS.get((platform, purpose))
    if limit is None:
        raise AttachmentError("不支持的附件用途。")
    if len(value) > limit[0]:
        raise AttachmentError(f"最多上传{limit[0]}个附件")
    result, names, paths = [], set(), set()
    for raw in value:
        if not isinstance(raw, Mapping) or _text(raw.get("platform")) != platform:
            raise AttachmentError("附件不属于这个平台，请重新上传。")
        path = _text(raw.get("file_path"))
        if platform == "ronghui" and not path.startswith("/unauth/download/"):
            raise AttachmentError("附件路径无效，请重新上传。")
        if platform == "yunda" and (not path or not _text(raw.get("new_name"))):
            raise AttachmentError("附件路径无效，请重新上传。")
        if platform == "yunda" and bool(STAGED_PATH.match(path)) != (purpose in STAGED_PURPOSES):
            raise AttachmentError("附件用途不符，请重新上传。")
        name = _text(raw.get("file_name") or raw.get("old_name"))
        if (platform, purpose) == ("yunda", "problem_publish"):
            old = _text(raw.get("old_name"))
            new = _text(raw.get("new_name"))
            if (not name or name != old or not _YUNDA_NAME.fullmatch(old) or not _YUNDA_NAME.fullmatch(new)
                    or problem_image_type(old) != problem_image_type(new)
                    or len(path) > 1000 or not re.fullmatch(r"/?[a-zA-Z0-9_一-龥./-]+", path)
                    or "//" in path or any(p in {".", ".."} for p in path.split("/"))
                    or path.rsplit("/", 1)[-1] != new or path in paths):
                raise AttachmentError("韵达图片回执无效或重复，请核对附件。")
            paths.add(path)
        if (platform, purpose) == ("ronghui", "problem_publish"):
            mime = problem_image_type(_text(raw.get("file_name")))
            ext = _text(raw.get("file_ext")).lower().lstrip(".")
            if ext and PROBLEM_IMAGE_TYPES.get(ext) != mime:
                raise AttachmentError("图片格式与文件名不一致，请重新上传。")
            if path != problem_image_path(path) or path in paths:
                raise AttachmentError("图片路径无效或重复，请重新上传。")
            paths.add(path)
        if name in names:
            raise AttachmentError("列表已经存在该附件!")
        names.add(name)
        result.append(dict(raw))
    return result


def ronghui_attachment_rows(items: Sequence[Mapping[str, Any]], user_info: Mapping[str, Any], now: dt.datetime,
                            upload_type: str, **extra: Any) -> list[dict[str, Any]]:
    """The attachment rows a Ronghui page saves next to its record (``addInfoToPicDataGrid``)."""
    rows = []
    for item in items:
        row = {
            "FILE_NAME": _text(item.get("file_name")), "FILE_SIZE": str(item.get("file_size_kb") or 0),
            "FILE_TYPE": ronghui_file_type(_text(item.get("file_ext"))),
            "UPLOAD_SITE": _text(user_info.get("loginSiteName")), "UPLOAD_SITE_CODE": _text(user_info.get("loginSiteCode")),
            "UPLOAD_MAN": _text(user_info.get("loginEmpName")), "UPLOAD_MAN_CODE": _text(user_info.get("loginEmpCode")),
            "UPLOAD_DATE": now.strftime("%Y-%m-%d %H:%M:%S"), "FILE_PATH": _text(item.get("file_path")),
            "FILE_UPLOAD_TYPE": upload_type,
        }
        row.update(extra)
        rows.append(row)
    return rows


def staged_descriptor(file_name: str, staged_id: str) -> dict[str, Any]:
    return {"platform": "yunda", "file_name": file_name, "old_name": file_name, "new_name": staged_id,
            "file_path": f"staged:{staged_id}"}


def yunda_file_arr(items: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    return [{"new_name": _text(item.get("new_name")), "old_name": _text(item.get("old_name")),
             "file_path": _text(item.get("file_path"))} for item in items]


__all__ = ["AttachmentError", "problem_image_path", "problem_image_type", "ronghui_problem_picture", "LIMITS", "STAGED_PATH", "STAGED_PURPOSES", "TRANSPORT_MAX", "staged_descriptor", "attachments", "check_upload", "ronghui_attachment_rows", "ronghui_descriptor",
           "ronghui_file_type", "yunda_descriptor", "yunda_file_arr"]
