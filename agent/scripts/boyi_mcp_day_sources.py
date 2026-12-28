"""Read complete day snapshots through the client's actual, current MCP tool catalogue."""
from __future__ import annotations

import asyncio
from datetime import date
import re
from time import monotonic

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, receipt_review
from agent.boyi_mcp.service_categories import CATEGORY_TO_TOOL
from scripts.boyi_mcp_orders import _call, _require, current_tools, supports

_SHIPPING = "review_shipping_day"
_WATCH = "list_transport_orders"
_DRIVERS = "review_delivery_day"
_SERVICE = "review_service_day"
_NAMES = {"shipping": _SHIPPING, "registered_orders": _WATCH, "delivery": _DRIVERS}
_IDENTITIES = {_SHIPPING: "waybill_no", _WATCH: "order_id", _DRIVERS: "waybill_no", _SERVICE: "item_ref"}
_MAX_PAGES = 500


class Client:
    """Bound sessions only. Every operation remains subject to server-side reauthorization."""
    def __init__(self, private):
        self.session = private
        self.tools = {}
        self.last_request = 0.0

    async def load(self):
        self.tools = await current_tools(self.session)

    def supports(self, name, platform, *, write=False):
        return supports(self.tools, name, platform, write=write)

    async def call_tool(self, name, parameters):
        platform = parameters.get("platform")
        spec = self.tools.get(name)
        _require(platform and spec is not None and Draft202012Validator(spec.inputSchema).is_valid(parameters))
        # Leave headroom for the service's private ingress limit. Do not retry.
        pause = self.last_request + 0.25 - monotonic()
        if pause > 0:
            await asyncio.sleep(pause)
        self.last_request = monotonic()
        return await self.session.call_tool(name, parameters)

    async def request(self, name, params, *, write=False, timeout=125):
        _require(self.supports(name, params["platform"], write=write))
        data = await _call(self, name, params, timeout=timeout)
        _require(data.get("platform") == params["platform"])
        for key in ("waybill_no", "order_id", "day", "case_ref", "ticket_ref", "preview_id"):
            if key in params:
                _require(data.get(key) == params[key])
        return data


def scopes(platforms):
    for platform in platforms:
        if platform == "best":
            yield platform, "shipping", _SHIPPING
            continue
        for name in ("registered_orders", "shipping"):
            yield platform, name, _NAMES[name]
        if platform == "ronghui":
            yield platform, "delivery", _DRIVERS
        for category in CATEGORY_TO_TOOL[platform]:
            yield platform, category, _SERVICE


async def _collect(client, platform, day, category, name):
    service = name == _SERVICE
    identity = _IDENTITIES[name]
    request = {"platform": platform, "day": day}
    if service:
        request.update(category=category)
    rows, keys = [], set()
    total, snapshot = None, None
    for page in range(1, _MAX_PAGES + 1):
        data = await client.request(name, {**request, "page": page})
        records = data["items"]
        count = data["source_total" if service else "total"]
        more = data["has_more_source_pages" if service else "has_more"]
        page_size = 20 if service else 40
        _require(type(count) is int and 0 <= count <= _MAX_PAGES * page_size
                 and type(data["page"]) is int and data["page"] == page and data["executed"] is False
                 and isinstance(records, list) and type(data["returned"]) is int and len(records) == data["returned"]
                 and data["status"] == ("read" if count or service else "no_data")
                 and (total is None or total == count) and more is (page * page_size < count))
        total = count
        expected = min(page_size, count - (page - 1) * page_size)
        if service:
            _require(data["category"] == category and len(records) <= expected
                     and data["complete"] is (page == 1 and not more))
        else:
            _require(len(records) == expected and re.fullmatch("[0-9a-f]{64}", data["snapshot"])
                     and (snapshot is None or snapshot == data["snapshot"]))
            snapshot = request["snapshot"] = data["snapshot"]
        for item in records:
            key = item[identity]
            _require(isinstance(key, str) and key and key not in keys)
            if "platform" in item:
                _require(item["platform"] == platform)
            keys.add(key)
            rows.append({**item, "source_page": page} if service else item)
        if not more:
            _require(service or len(rows) == total)
            return {"platform": platform, "scope": category, "status": "read" if rows else "no_data",
                    "source_total": total, "selected": len(rows), "pages": page, "items": rows}
    raise ToolProblem("超过可核对的原站分页范围。")


async def read_scope(client, platform, day, category, name):
    missing = {"platform": platform, "scope": category, "source_total": None, "selected": None, "items": []}
    if not client.supports(name, platform):
        return {**missing, "status": "not_granted"}
    try:
        observed = await _collect(client, platform, day, category, name)
        # Work lists have no server snapshot id. Cross-check every page before
        # combining them. Never execute from a truncated or shifting list.
        if name == _SERVICE and observed["pages"] > 1:
            second = await _collect(client, platform, day, category, name)
            if observed != second:
                return {**missing, "status": "changed"}
        return observed
    except Exception:
        return {**missing, "status": "failed"}


async def receipt(client, platform, number, day, end):
    query = {"platform": platform, "waybill_no": number, "direction": "send", "date_from": day, "date_to": end}
    if not all(client.supports(name, platform) for name in ("query_receipts", "review_receipt_evidence")):
        return {"status": "not_granted"}
    try:
        _require(0 <= (date.fromisoformat(end) - date.fromisoformat(day)).days < 7)
        answer = await client.request("query_receipts", query)
        _require(all(answer.get(k) == v for k, v in query.items()) and answer["complete"] is True
                 and answer["has_next"] is False and type(answer["total"]) is int and answer["total"] == len(answer["rows"]))
        if not answer["total"]:
            return {"status": "no_data"}
        if answer["total"] != 1:
            return {"status": "ambiguous"}
        row = answer["rows"][0]
        identifier = row.get("receipt_no")
        _require(identifier and row["waybill_no"] == number and row["platform"] == platform and row["direction"] == "send")
        reviewed = await client.request("review_receipt_evidence", {**query, "receipt_no": identifier})
        _require(all(reviewed.get(k) == v for k, v in query.items()) and reviewed["receipt_no"] == identifier
                 and reviewed["approval_submitted"] is False and reviewed["executed"] is False)
        if reviewed["status"] == "cross_checked":
            count = row["photo_count"]
            _require(type(count) is int and 0 < count < receipt_review.MAX_PHOTOS
                     and type(reviewed["record_count"]) is int and reviewed["record_count"] == 1
                     and all(type(reviewed[k]) is int and reviewed[k] == count
                             for k in ("record_photo_count", "visible_receipt_photo_count"))
                     and reviewed["photo_counts_match"] is True and reviewed["missing"] == [] and reviewed["blockers"] == []
                     and row["audit_status"] == reviewed["audit_status"]
                     and reviewed["audit_state"] == receipt_review._AUDIT[row["audit_status"]])
        return {key: reviewed[key] for key in ("status", "audit_state", "photo_counts_match", "missing")}
    except Exception:
        return {"status": "failed"}
