"""Connect two already initialized MCP sessions. No browser launch or saved login state."""
from __future__ import annotations

import asyncio
import json
import re
import time

from scripts import boyi_mcp_forms as forms
from scripts import boyi_mcp_page as page

_STATES = {
    "inspect": {"inspected", "blocked"},
    "locate": {"blocked", "row_matched", "scans_matched", "problems_matched", "unverified", "number_staged"},
    "fill": {"blocked", "partial_check_manually", "human_required"},
    "revise": {"blocked", "partial_check_manually", "human_required"},
    "review": {"blocked", "reviewed"},
    "stage_amendment": {"blocked", "local_preview", "current_matches_after"},
    "check_amendment": {"blocked", "current_matches_before", "current_matches_after"},
}


def _verify(name, arguments, reply):
    if reply.isError or not reply.meta or not reply.structuredContent:
        raise ValueError
    # Bind the content to the local, reviewed template and the exact caller's inputs.
    # Any server mismatch, stale file or provider without private metadata fails closed.
    expected = page.prepare(arguments) if name == page.NAME else forms.execute(name, arguments)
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
    return source, expected


def _review(parsed, arguments):
    checks = parsed["checks"]
    expected = set(arguments["waybill"])
    verified = parsed["verified_fields"]
    if (parsed.get("quote_accepted") is not False or not isinstance(checks, dict)
            or set(checks) != set(forms._REVIEW_FACTS)):
        raise ValueError
    for name, state in checks.items():
        allowed = ("matched", "mismatch", "unavailable") if name in expected else ("observed", "unavailable")
        if state not in allowed:
            raise ValueError
    actual = expected - {k for k in checks if checks[k] != "matched"}
    if not isinstance(verified, list) or set(verified) != actual or len(verified) != len(actual):
        raise ValueError
    quote = parsed["displayed_quote"]
    if quote is not None and (actual != expected or not isinstance(quote, str)
                              or not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,2})?", quote)):
        raise ValueError
    return {"verified_fields": verified, "checks": checks, "quote_accepted": False, "displayed_quote": quote}


def _result(response, arguments, inspection=None):
    if response.isError or len(response.content) != 1:
        raise ValueError
    raw = response.content[0].text
    if len(raw) > 8192 or raw.count("```json") != 1:
        raise ValueError
    parsed = json.loads(raw.split("```json", 1)[1].split("```", 1)[0])
    if inspection is not None:
        return page.project(parsed, inspection)
    state = parsed["status"]
    if (state not in _STATES[arguments["mode"]] or parsed.get("submitted") is not False
            or parsed.get("platform", arguments["platform"]) != arguments["platform"]):
        raise ValueError
    many = {"scan": "scans_matched", "problem_received": "problems_matched", "problem_reported": "problems_matched"}
    if state in many.values():
        count = parsed.get("visible_count")
        purpose = arguments.get("purpose")
        if (arguments["platform"] != "best" or state != many.get(purpose)
                or parsed.get("purpose") != purpose or parsed.get("platform") != "best"
                or type(count) is not int or not 1 <= count <= 200 or parsed.get("complete") is not False
                or parsed.get("query_sent") is not True or parsed.get("retry_allowed") is not False):
            raise ValueError
        result = {"status": state, "visible_count": count, "complete": False, "query_sent": True,
                  "submitted": False, "retry_allowed": False}
        if state == "problems_matched":
            states = parsed.get("states")
            known = {"未处理", "处理中", "已处理", "未回复", "已回复", "待回复", "已完结", "待处理", None}
            if not isinstance(states, list) or len(states) != count or any(x not in known for x in states):
                raise ValueError
            result["states"] = states
        return result
    if arguments.get("purpose") in many and state in {"row_matched", "number_staged"}:
        raise ValueError
    projected = {"status": state, "submitted": False, "retry_allowed": False}
    if state == "row_matched" and arguments["platform"] == "best" and arguments.get("purpose") in forms._BEST_FACTS:
        purpose = arguments["purpose"]
        if parsed.get("purpose") != purpose or parsed.get("platform") != "best" or parsed.get("query_sent") is not True:
            raise ValueError
        facts, fields = parsed["visible_facts"], forms._BEST_FACTS[purpose]
        if facts is not None:
            if not isinstance(facts, dict) or set(facts) != fields.keys():
                raise ValueError
            for key, value in facts.items():
                states = fields[key][1]
                if value is None:
                    continue
                if states and value not in states:
                    raise ValueError
                if states is None and (type(value) is not int or not 0 <= value <= 999999):
                    raise ValueError
        projected.update(visible_facts=facts, complete=False)
    if arguments["mode"] == "review" or arguments["mode"] in forms._AMEND_MODES:
        if state == "blocked":
            if parsed.get("reason") in ("wrong_page_or_controls", "wrong_page_or_login", "unbound_form",
                                        "draft_mismatch", "review_changed", "unverified_record",
                                        "record_changed", "preview_unavailable", "expired_or_embedded"):
                projected["reason"] = parsed["reason"]
            return projected
        if parsed.get("platform") != arguments["platform"] or parsed.get("retry_allowed") is not False:
            raise ValueError
        if state == "reviewed":
            return {**projected, **_review(parsed, arguments)}
        changed = [k for k in forms._CONTACTS if arguments["before"][k].strip() != arguments["after"][k].strip()]
        if (parsed.get("platform_write") is not False or parsed.get("verified_fields") != list(forms._CONTACTS)
                or changed != [parsed.get("changed_field")]):
            raise ValueError
        return {**projected, "platform_write": False, "changed_field": changed[0],
                "verified_fields": list(forms._CONTACTS)}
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
    if type(page_id) is not int or page_id < 1 or tool not in {"prepare_form_transfer", "prepare_waybill_lookup", page.NAME}:
        raise ValueError("需要明确的 Chrome 页签和受支持的原页工具。")
    try:
        reply = await asyncio.wait_for(boyi.call_tool(tool, arguments), timeout=10)
        function, expected = _verify(tool, arguments, reply)
    except Exception:
        return {"status": "transfer_unavailable", "browser_called": False, "retry_allowed": False}
    try:
        result = await asyncio.wait_for(chrome_devtools.call_tool("evaluate_script", {
            "pageId": page_id, "function": function, "waitForStableDom": False, "dialogAction": "dismiss",
        }), timeout=20)
        return _result(result, arguments, expected if tool == page.NAME else None)
    except Exception:
        return {"status": "outcome_unknown", "browser_called": True, "retry_allowed": False}
