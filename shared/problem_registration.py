"""Local problem registration preview. This module grants no business permissions."""
from __future__ import annotations

import re

from shared.original_page_attachments import LIMITS, MB
from shared.platform_reports import ACCOUNTS, COMMON, LABELS

PREPARE = "prepare_problem_registration"
REVIEW = "open_problem_review"
NAMES = frozenset({PREPARE, REVIEW})
TTL_SECONDS = 15 * 60
# 原站发布页的校验比通用查件严格。百世只有本机预览，不能推断登记页的上限。
NUMBERS = {
    "ronghui": r"^(?:R(?:[0-9]{11}|[0-9]{15})|RC[A-Z0-9]{1,34}|200[0-9]{1,33})$",
    "yunda": r"^(?!(?:000|200))(?:[0-9]{9}|[0-9]{12})$",
    "best": r"^(?:[0-9]{10,11}|[0-9]{14})$",
}
_ALIASES = {
    "price_default": ("邵阳大祥站", "大祥站", "大祥"),
    "ronghui_daxiang_s": ("邵阳大祥S站", "大祥S站", "大祥S"),
    "ronghui_self_pickup_problem": ("邵阳自提部", "自提部"),
    "ronghui_default": ("邵阳操作场", "操作场"),
    "yunda_default": ("韵达一级网点", "韵达快运", "韵达"),
    "best_default": ("百世快运网点", "百世快运", "百世"),
}
FIELDS = {
    **COMMON,
    "waybill_no": {"type": "string", "pattern": "^[A-Za-z0-9]{3,36}$", "maxLength": 36},
    "content": {"type": "string", "minLength": 1, "maxLength": 500, "description": "本人给出的问题件原文。"},
    "category": {"type": "string", "minLength": 1, "maxLength": 60, "description": "原站问题类型，韵达为类型编码。"},
    "owner_type": {"type": "string", "minLength": 1, "maxLength": 60, "description": "融辉责任类型。"},
    "notify_site_codes": {"type": "array", "minItems": 1, "maxItems": 3, "uniqueItems": True,
                          "items": {"type": "string", "pattern": "^[a-zA-Z0-9_-]{1,30}$", "maxLength": 30}},
    "notify_site": {"type": "string", "minLength": 1, "maxLength": 80, "description": "融辉通知网点名称。"},
}
REQUIRED = ("platform", "account_id", "waybill_no", "content")
SCHEMA = {"type": "object", "additionalProperties": False, "properties": FIELDS, "required": list(REQUIRED)}


def account_options():
    return [{"platform": platform, "account_id": key, "label": name if name.startswith(LABELS[platform])
             else LABELS[platform] + " · " + name, "aliases": list(_ALIASES[key])}
            for platform, accounts in ACCOUNTS.items() for key, name in accounts]


def settings():
    limits = {platform: list(LIMITS[platform, "problem_publish"]) for platform in ("ronghui", "yunda")}
    return {"accounts": account_options(), "numbers": NUMBERS, "labels": LABELS, "limits": limits,
            "preview_limit": [6, 5 * MB], "expires_in": TTL_SECONDS}


def checked(args):
    if (not isinstance(args, dict) or set(args) - FIELDS.keys() or not set(REQUIRED) <= args.keys()
            or not all(isinstance(v, str) and v and v == v.strip() and len(v) <= FIELDS[k].get("maxLength", 60)
                       and not re.search(r"[\x00-\x09\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", v)
                       and (k == "content" or "\n" not in v) for k, v in args.items() if k != "notify_site_codes")):
        raise ValueError("请按原话填写一个平台、业务账号、单号和问题件内容。")
    platform = args["platform"]
    if platform not in ACCOUNTS or args["account_id"] not in dict(ACCOUNTS[platform]):
        raise ValueError("业务账号与平台不匹配，请先确认账号。")
    number = args["waybill_no"].upper()
    if not re.fullmatch(NUMBERS[platform], number):
        raise ValueError("请核对该平台的单号格式。")
    if len(args["content"].encode("utf-16-le")) > 1000:
        raise ValueError("问题件内容超过预览长度，请由本人精简后再核对。")
    if platform != "ronghui" and {"owner_type", "notify_site"} & args.keys():
        raise ValueError("责任类型和通知网点名称仅限融辉。")
    if platform == "yunda" and "category" in args and not re.fullmatch(r"[1-9][0-9]{0,8}", args["category"]):
        raise ValueError("请提供韵达原站类型编码。")
    if "notify_site_codes" in args:
        codes = args["notify_site_codes"]
        pattern = r"[1-9][0-9]{0,11}" if platform == "yunda" else r"[a-zA-Z0-9_-]{1,30}"
        if (platform == "best" or not isinstance(codes, list) or not 1 <= len(codes) <= (3 if platform == "yunda" else 1)
                or not all(isinstance(code, str) and re.fullmatch(pattern, code) for code in codes)
                or len(codes) != len(set(codes))):
            raise ValueError("请核对原站通知网点编码及数量。")
    return {**args, "waybill_no": number}


def summary(values):
    """Return only a redacted local preflight. Original text and files are never tool output."""
    draft = checked(values)
    platform = draft["platform"]
    missing = [key for key in ({"ronghui": ("category", "owner_type", "notify_site_codes", "notify_site"),
                                "yunda": ("category", "notify_site_codes"), "best": ("category",)})[platform]
               if key not in draft]
    if platform == "best":
        notice = "百世登记还需本人在原站核对，本机只预览。"
    elif platform == "yunda" and draft.get("category") in {"570", "572"}:
        notice = "该类型还需填写韵达专用字段，请本人到原站核对。"
    else:
        notice = "未核实原站，未上传或登记。需要附图时请本人在本机核对窗口选图或粘贴。"
    return {"status": "preview", "platform": platform, "account_id": draft["account_id"],
            "account": dict(ACCOUNTS[platform])[draft["account_id"]],
            "waybill_suffix": draft["waybill_no"][-4:] if len(draft["waybill_no"]) > 6 else "",
            "content_length": len(draft["content"]), "missing": missing, "message": notice,
            "source_verified": False, "executed": False, "retry_allowed": False, "write_enabled": False}
