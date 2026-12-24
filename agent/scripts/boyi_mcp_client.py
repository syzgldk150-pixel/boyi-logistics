"""Connect two already initialized MCP sessions. No browser launch or saved login state."""
from __future__ import annotations

import asyncio
import json
import time

from scripts import boyi_mcp_forms as forms

_STATES = {
    "inspect": {"inspected", "blocked"},
    "locate": {"blocked", "row_matched", "unverified", "number_staged"},
    "fill": {"blocked", "partial_check_manually", "human_required"},
    "revise": {"blocked", "partial_check_manually", "human_required"},
}


def _verify(name, arguments, reply):
    if reply.isError or not reply.meta or not reply.structuredContent:
        raise ValueError
    # Bind the content to the local, reviewed template and the exact caller's inputs.
    # Any server mismatch, stale file or provider without private metadata fails closed.
    expected = forms.execute(name, arguments)
    generated = expected.pop("_form_transfer")["function"]
    expires = reply.structuredContent.get("expires_ms")
    if type(expires) is not int or not time.time() * 1000 < expires <= expected["expires_ms"] + 1000:
        raise ValueError
    if reply.structuredContent.get("status") != "prepared" or reply.structuredContent.get("executed") is not False:
        raise ValueError
    marker = '"expires": ' + str(expected["expires_ms"]) + '}'
    if generated.count(marker) != 1:
        raise ValueError
    source = generated.replace(marker, '"expires": ' + str(expires) + '}')
    if reply.meta.get("boyiForm") != {"function": source}:
        raise ValueError
    return source


def _result(response, arguments):
    if response.isError or len(response.content) != 1:
        raise ValueError
    raw = response.content[0].text
    if len(raw) > 8192 or raw.count("```json") != 1:
        raise ValueError
    parsed = json.loads(raw.split("```json", 1)[1].split("```", 1)[0])
    state = parsed["status"]
    if (state not in _STATES[arguments["mode"]] or parsed.get("submitted") is not False
            or parsed.get("platform", arguments["platform"]) != arguments["platform"]):
        raise ValueError
    projected = {"status": state, "submitted": False, "retry_allowed": False}
    for field in ("available", "unavailable", "written", "verified_fields", "fields"):
        if field in parsed:
            keys = parsed[field]
            if not isinstance(keys, list) or not set(keys).issubset(forms._FIELDS):
                raise ValueError
            projected[field] = keys
    if state == "human_required" and set(projected.get("verified_fields", [])) != set(arguments["waybill"]):
        raise ValueError
    for field in ("has_number", "allocation_check_empty", "stage_only", "query_sent", "query_attempted"):
        if field in parsed and type(parsed[field]) in (bool, type(None)):
            projected[field] = parsed[field]
    return projected


async def run_page_step(boyi, chrome_devtools, *, page_id: int, tool: str, arguments: dict) -> dict:
    """Pass an allowlisted action to one specific user-selected tab, at most once."""
    if type(page_id) is not int or page_id < 1 or tool not in {"prepare_form_transfer", "prepare_waybill_lookup"}:
        raise ValueError("需要明确的 Chrome 页签和受支持的原页工具。")
    try:
        reply = await asyncio.wait_for(boyi.call_tool(tool, arguments), timeout=10)
        function = _verify(tool, arguments, reply)
    except Exception:
        return {"status": "transfer_unavailable", "browser_called": False, "retry_allowed": False}
    try:
        result = await asyncio.wait_for(chrome_devtools.call_tool("evaluate_script", {
            "pageId": page_id, "function": function, "waitForStableDom": False, "dialogAction": "dismiss",
        }), timeout=20)
        return _result(result, arguments)
    except Exception:
        return {"status": "outcome_unknown", "browser_called": True, "retry_allowed": False}
