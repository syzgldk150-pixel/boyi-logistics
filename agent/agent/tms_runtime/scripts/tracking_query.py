"""Unified waybill tracking dispatcher for console and Feishu."""

from __future__ import annotations

import json
from typing import Any

from agent.tms_runtime.scripts import best_waybill_tracking
from agent.tms_runtime.scripts import ronghui_tms_tracking
from agent.tms_runtime.scripts import yunda_waybill_tracking
from agent.tracking_number_validation import infer_tracking_provider, normalize_tracking_number


def _resolve_tracking_number(params: dict[str, Any]) -> str:
    for key in (
        "tracking_number",
        "trackingNumber",
        "bill_code",
        "billCode",
        "waybill_no",
        "waybillNo",
        "ship_id",
        "shipId",
    ):
        code = normalize_tracking_number(params.get(key))
        if code:
            return code
    raw_items = params.get("items")
    if isinstance(raw_items, list):
        for item in raw_items:
            if isinstance(item, dict):
                code = _resolve_tracking_number(item)
            else:
                code = normalize_tracking_number(item)
            if code:
                return code
    return ""


def detect_tracking_provider(tracking_number: str, provider: Any = "") -> str:
    hint = str(provider or "").strip().lower()
    if hint in {"ronghui", "yunda", "best", "zhuanxian"}:
        return hint
    return infer_tracking_provider(tracking_number)


def _zhuanxian_response(tracking_number: str) -> dict[str, Any]:
    return {
        "ok": True,
        "type": "zhuanxian",
        "tracking_number": tracking_number,
        "contact": {
            "company": "专线物流",
            "phone": "",
            "hours": "",
            "note": "专线单号不支持在线轨迹查询，请直接联系物流公司客服查询货物状态。",
        },
    }


def query_tracking(params: dict[str, Any]) -> dict[str, Any]:
    params = params or {}
    tracking_number = _resolve_tracking_number(params)
    if not tracking_number:
        return {"ok": False, "error": "缺少运单号"}

    provider = detect_tracking_provider(tracking_number, params.get("provider"))
    if provider == "best":
        return best_waybill_tracking.run_once({**params, "tracking_number": tracking_number})
    if provider == "ronghui":
        return ronghui_tms_tracking.run_once({**params, "tracking_number": tracking_number})
    if provider == "yunda":
        return yunda_waybill_tracking.run_once(
            {**params, "tracking_number": tracking_number, "session_profile": params.get("session_profile") or "yunda"}
        )
    if provider == "zhuanxian":
        return _zhuanxian_response(tracking_number)

    return {
        "ok": False,
        "error": "无法识别单号类型，请输入 R/RC/200 开头的融辉单号、百世快运单号、纯数字韵达单号或 000 开头的专线单号",
    }


def run_once(params: dict[str, Any]) -> dict[str, Any]:
    return query_tracking(params or {})


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(run_once(json.loads(sys.stdin.read() or "{}")), ensure_ascii=False, default=str))
