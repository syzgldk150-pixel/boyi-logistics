"""Closed input and view contracts for the two trusted human entry points."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import re

from agent.boyi_mcp import ToolProblem, transport
from agent.waybill_order.labels import LABELS, REQUIRED
from shared.redaction import REDACTED, redact_text
from shared.waybill_entry_extensions import WAYBILL_ENTRY_DRAFT_MAX_LENGTHS
from shared.waybill_links import MANUAL_WAYBILL_EDIT_FIELDS, WAYBILL_LINK_PLATFORMS as CARRIERS


FIELDS = {
    key: ({"type": "boolean"} if key == "receipt_required" else
          {"type": "string", "maxLength": WAYBILL_ENTRY_DRAFT_MAX_LENGTHS.get(key, 500)})
    for key in LABELS
}
FIELDS_SCHEMA = {"type": "object", "additionalProperties": False, "properties": FIELDS}
ID = {"type": "string", "pattern": "^[a-f0-9-]{36}$"}
REV = {"type": "integer", "minimum": 1, "maximum": 2147483647}
OPTION = {"type": "string", "pattern": "^[0-9a-zA-Z._-]{1,80}$"}
_GRADES = {"type": "object", "additionalProperties": False,
           "properties": {k: {"enum": ["correct", "wrong", "missing", "extra", "uncertain"]} for k in FIELDS}}
_RESULT = {"type": "object", "additionalProperties": False,
           "required": ["model", "status", "changes", "grades", "swapped", "duration_ms"],
           "properties": {"model": {"type": "string", "maxLength": 100}, "status": {"enum": ["ok", "failed"]},
                          "message": {"type": "string", "maxLength": 200}, "grades": _GRADES,
                          "changes": {"type": "integer", "minimum": 0, "maximum": 30},
                          "swapped": {"type": "boolean"}, "duration_ms": {"type": "integer", "minimum": 0}}}
_BENCHMARK = {"group": {"enum": ["printed", "handwriting", "screenshot"]},
              "split": {"enum": ["development", "evaluation"]}}
_PAIR = {"type": "object", "additionalProperties": False, "required": ["group", "split", "pair"],
         "properties": {**_BENCHMARK, "pair": {"type": "object", "additionalProperties": False,
                         "required": ["qwen", "paddle"], "properties": {"qwen": _RESULT, "paddle": _RESULT}}}}
ACTIONS = {
    "parse_text": ("text",), "list": (), "settings": (), "switch": ("engine",),
    "report": ("records",), "compare": ("image", "fields", "group", "split", "approved_sample"),
    "start": ("fields",), "status": ("id",), "open": ("id",), "convert": ("id", "version"),
    "save": ("id", "version", "fields"), "quote": ("id", "version", "fields"),
    "service": ("id", "version", "choice"), "select": ("id", "version", "offer"),
    "prefill": ("id", "version", "offer"),
    "estimate": ("id", "version", "offer"), "save_boyi": ("id", "version", "manual"),
    "confirm": ("id", "version", "offer"), "reconcile": ("id", "version"),
    "recognize": ("id", "version", "image"),
}
OPTIONAL = {"confirm": ("manual", "auto_print"), "convert": ("fields",), "start": ("manual_id", "financial_review"), "quote": ("financial_review",), "save": ("financial_review",)}
_SCHEMA = {
    "text": {"type": "string", "minLength": 1, "maxLength": 4000},
    "id": ID, "version": REV, "fields": FIELDS_SCHEMA, "offer": OPTION, "choice": OPTION,
    "financial_review": {"type": "boolean"}, "auto_print": {"type": "boolean"},
    "manual": {"type": "object", "additionalProperties": False, "required": list(MANUAL_WAYBILL_EDIT_FIELDS),
               "properties": {k: {"type": "string", "maxLength": 4000} for k in MANUAL_WAYBILL_EDIT_FIELDS}},
    "manual_id": {"type": "integer", "minimum": 1}, "engine": {"enum": ["qwen", "paddle"]},
    **_BENCHMARK, "approved_sample": {"const": True},
    "records": {"type": "array", "minItems": 1, "maxItems": 100, "items": _PAIR},
    "image": {"type": "string", "minLength": 4, "maxLength": 11_184_812},
}
INPUT = {"type": "object", "oneOf": [
    {"type": "object", "additionalProperties": False, "required": ["action", *keys],
     "properties": {"action": {"const": action},
                    **{k: _SCHEMA[k] for k in (*keys, *OPTIONAL.get(action, ()))}}}
    for action, keys in ACTIONS.items()
]}


class OrderError(ValueError):
    """Only safe, bounded explanations. No raw upstream messages or customer data."""


@dataclass(frozen=True, repr=False)
class Caller:
    person_id: str
    actor: object
    channel: str
    chat_id: str = ""
    message_id: str = ""
    super_admin: bool = False
    source: dict = field(default_factory=dict)


def clean_fields(fields):
    if not isinstance(fields, dict) or set(fields) - LABELS.keys():
        raise OrderError("开单资料字段无效。客户运费、代收和其他资金信息不在此提交。")
    out = {}
    for key, value in fields.items():
        if key == "receipt_required" and type(value) is bool:
            out[key] = value
            continue
        if not isinstance(value, str) or key == "receipt_required" or len(value) > FIELDS[key]["maxLength"]:
            raise OrderError(f"请核对{LABELS[key]}格式和长度。")
        value = value.replace("\r\n", "\n").strip()
        if not value:
            continue
        if (REDACTED in value or value != redact_text(value)
                or re.search(r"[\x00-\x09\x0b-\x1f\u200b-\u200f\u202a-\u202e\u2066-\u2069]", value)):
            raise OrderError(f"请核对{LABELS[key]}，不要填写凭据或隐藏字符。")
        out[key] = value
    return out


def draft_state(fields, *, origin=None, financial_review=False, manual_id=None):
    """Creation always starts before selection, authorization to submit or carrier contact."""
    origin = origin or {}
    inquiry = bool(origin.get("image_key"))
    return {"kind": "inquiry" if inquiry else "order", "phase": "inquiry" if inquiry else "draft",
            "financial_review": financial_review, "source_review": origin.get("payment_review") is True,
            "origin": origin, "fields": clean_fields(fields), "manual_id": manual_id,
            "selected": "", "message": "", "quote": {}}


def quote_inputs(fields, *, trial=False, service=""):
    address = fields.get("receiver_address", "")
    if len(address) < 5:
        raise OrderError("请填写完整的收件地址。")
    inputs = {"address": address}
    for name, key in (("weight_kg", "weight"), ("volume_m3", "volume")):
        value = fields.get(name, "")
        if key == "volume" and trial and not value:
            continue
        if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,6})?", value) or Decimal(value) <= 0:
            raise OrderError(f"请填写大于零的{LABELS[name]}。")
        inputs[key] = float(value)
    if service:
        inputs["best_service"] = service
    return inputs


def browser_fields(state):
    """A fresh, verified, single-line selection. No account, prices or extra fields."""
    if state.get("manual_id") or state.get("kind") != "order" or state.get("phase") != "selected":
        raise OrderError("只支持在本人新录入、已选方案的草稿上预填。")
    fields = state["fields"]
    for key in transport.FORM_FIELDS:
        value = fields.get(key, "")
        if (not value or re.search(r"[\x00-\x1f\x7f<>]", value)
                or (key.endswith("_phone") and not re.fullmatch(r"1[3-9][0-9]{9}", value))
                or (key == "quantity_lines" and not re.fullmatch(r"[1-9][0-9]{0,5}", value))):
            raise OrderError(f"请核对{LABELS[key]}。原站预填仅支持单行货物和完整手机。")
    return {key: fields[key] for key in transport.FORM_FIELDS}


def verify_fields(fields, offer):
    quote_inputs(fields)
    missing = [LABELS[k] for k in REQUIRED if not fields.get(k)]
    if missing:
        raise OrderError("请补齐" + "、".join(missing) + "。")
    if any(re.search(r"[*＊…•]", v) for v in fields.values() if isinstance(v, str)):
        raise OrderError("开单资料可能已遮蔽，请先核对。")
    try:
        transport._entry({k: v for k, v in fields.items() if k in transport._ENTRY["properties"]})
    except (ToolProblem, ValueError):
        raise OrderError("请核对收发电话、货物明细、件数和计量单位。") from None
    if fields.get("payment_method") not in (None, "现付", "寄付"):
        raise OrderError("该结算方式需另行人工核实，无法按本次普通试算出单。")
    if fields.get("delivery_method") and fields["delivery_method"].replace("送货", "派送") != offer["delivery"]:
        raise OrderError("送货方式与选中方案不一致，请更新资料后重新查询。")
    # The local arrival county is not the carrier's dispatch outlet.
    if not offer.get("site") or offer["scope"] == "unverified":
        raise OrderError("尚未取得本票可复核的网点或加收信息。")
