"""One current Service V2 invocation, with account and generation bound to the offers."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import re
from uuid import uuid4

from agent.boyi_mcp import quote_read
from agent.boyi_mcp.quote_results import parse_decimal
from agent.waybill_order.contract import CARRIERS, OrderError
from shared.automation_project_authorization import AutomationEntrypoint, canonical_sha256
from shared.redaction import redact_text


def _text(value):
    return redact_text(value.strip()) if isinstance(value, str) else ""


def _lines(value):
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        raise ValueError
    return [_text(x) for x in value if x.strip()]


def _notices(raw):
    result = {}
    for mode, item in (raw or {}).items():
        if mode not in {"派送", "自提"} or item.get("scope") not in {"ticket", "site", "unverified"}:
            raise ValueError
        choices = []
        for option in item.get("choices", []):
            code, label = option["value"], _text(option["label"])
            if not label or not re.fullmatch(r"[0-9A-Za-z._-]{1,64}", code) or any(c["value"] == code for c in choices):
                raise ValueError
            choices.append({"label": label, "value": code})
        result[mode] = {"site": _text(item.get("site")), "lines": _lines(item["lines"]),
                        "scope": item["scope"], "site_details": _lines(item.get("site_details", [])),
                        "choices": choices, "selected": _text(item.get("selected"))}
    return result


def _provider(key, source, *, failed):
    result = {"platform": key, "name": CARRIERS[key], "offers": [], "notices": {},
              "details": [], "warnings": [], "error": ""}
    try:
        result.update(details=_lines(source.get("details", [])), warnings=_lines(source.get("warnings", [])),
                      notices=_notices(source.get("delivery_notices")))
        if failed or source["status"] != "success":
            result["error"] = _text(source.get("error")) or "本次查询失败，未采用任何价格。"
            return result
        verified = quote_read._items(key, source)
        rows = []
        for meta, raw in zip(verified, source["quotes"], strict=True):
            mode = meta["delivery_method"]
            notice = result["notices"].get(mode, {})
            label = _text(raw["label"])
            site = _text(raw.get("site_name") or source.get("site_name"))
            if not label or (notice.get("site") and site and site != notice["site"]):
                raise ValueError
            selected = notice.get("selected", "")
            if notice.get("choices") and selected not in [o["value"] for o in notice["choices"]]:
                raise ValueError
            rows.append({
                "id": uuid4().hex, "platform": key, "delivery": mode, "label": label,
                "product": _text(raw.get("product_name")) or meta["product"], "amount": meta["amount"],
                "site": site, "scope": notice.get("scope", "unverified"),
                "surcharges": notice.get("lines", []), "service": selected,
                "service_name": next((o["label"] for o in notice.get("choices", []) if o["value"] == selected), ""),
            })
        result["offers"] = rows
    except (ValueError, AttributeError, KeyError, TypeError):
        result["error"] = "本次报价资料不完整，无法核实价格、配送方式或加收条件。"
    return result


def project(data, *, failed=False):
    return [_provider(key, data.get(key) or {}, failed=failed) for key in CARRIERS]


def selected_offer(quote, offer_id):
    rows = [row for item in quote.get("providers", []) for row in item["offers"] if row["id"] == offer_id]
    if len(rows) != 1:
        raise OrderError("请从最新一轮报价中选择产品和送货方式。")
    return rows[0]


def same_terms(previous, current, choice):
    """Equality only. No inferred rates, fee arithmetic or default option."""
    key = choice["platform"]
    if (previous.get("binding") != current.get("binding") or not previous.get("accounts", {}).get(key)
            or previous["accounts"][key] != current.get("accounts", {}).get(key)):
        return False
    rows = [o for p in current["providers"] if p["platform"] == key for o in p["offers"]
            if all(o[k] == choice[k] for k in ("delivery", "label", "product", "site", "service", "service_name"))]
    if len(rows) != 1:
        return False
    new = rows[0]
    # The mode's site advisories, service conditions and source explanations also matter.
    def terms(q):
        provider = next(p for p in q["providers"] if p["platform"] == key)
        return provider["notices"].get(choice["delivery"]), provider["warnings"]
    return (parse_decimal(new["amount"]) == parse_decimal(choice["amount"]) and new["scope"] == choice["scope"]
            and new["surcharges"] == choice["surcharges"] and terms(previous) == terms(current))


def _binding(entry):
    return canonical_sha256([entry.automation_id, entry.committed_generation, entry.package_sha256,
                             entry.project_config_version, entry.account_bindings_sha256])


class QuotePlugin:
    def __init__(self, policy):
        self.policy = policy

    def _instance(self):
        candidates = [e for e in self.policy._plugin_catalog.list(include_disabled=False)
                      if e.plugin_id == "quote_prices_v2" and e.enabled]
        if len(candidates) != 1:
            raise OrderError("请在自动化中启用唯一的三平台报价插件。")
        entry = candidates[0]
        if (not entry.configured or entry.runtime_model != "SERVICE_V2" or not entry.committed_generation
                or entry.committed_generation != entry.target_generation or entry.active_version != entry.installed_version):
            raise OrderError("三平台报价实例正在切换或尚未就绪，请稍后重新查询。")
        accounts = {}
        for name in CARRIERS:
            raw = entry.account_bindings.get(name + "_quote")
            values = list(raw) if isinstance(raw, (tuple, list)) else [raw]
            if len(values) != 1 or not isinstance(values[0], str) or not values[0].strip():
                raise OrderError(f"{CARRIERS[name]}报价账号无法唯一确定。")
            accounts[name] = values[0]
        return entry, accounts

    async def check(self, snapshot):
        entry, accounts = await asyncio.to_thread(self._instance)
        if snapshot["binding"] != _binding(entry) or accounts != snapshot["accounts"]:
            raise OrderError("报价插件或账号已变化，请重新查询三家报价。")

    async def fetch(self, caller, inputs, request_id):
        entry, accounts = await asyncio.to_thread(self._instance)
        feishu = caller.channel == "feishu"
        contribution = "command" if feishu else "quote"
        if contribution not in entry.current_enabled_entrypoints:
            raise OrderError("当前渠道的三平台报价入口未启用。")
        context = {"dynamic_inputs": inputs}
        if feishu:
            context.update(event_id=request_id, chat_id=caller.chat_id)
        receipt = await self.policy.invoke_trusted_and_wait(
            entry.automation_id, actor=caller.actor,
            entrypoint=AutomationEntrypoint.FEISHU if feishu else AutomationEntrypoint.CONSOLE,
            contribution_id=contribution, request_id=request_id,
            idempotency_key=f"order:{caller.channel}:{request_id}",
            trusted_context=context, expected_automation_generation=entry.committed_generation,
            expected_project_configuration_version=entry.project_config_version, timeout_seconds=120)
        if not receipt or receipt.get("running"):
            raise OrderError("本次报价仍未完成，请稍后重新查询。")
        invocation_id = receipt["invocation_id"]
        row = await asyncio.to_thread(self.policy.direct_invocations.repository.get, invocation_id)
        if (not row or row["source"] != caller.channel or row["actor_id"] != caller.actor.actor_id
                or row["automation_id"] != entry.automation_id or row["generation"] != entry.committed_generation
                or row["plugin_id"] != entry.plugin_id or row["plugin_version"] != entry.active_version
                or row["request_id"] != request_id
                or row["arguments_json"] != inputs or row["invocation_id"] != invocation_id):
            raise OrderError("报价与当前请求或账号不匹配，请重新查询。")
        failed = row["status"] == "FAILED"
        if failed:
            # Never keep a price from a failed invocation. Retain visible site/service inputs.
            data = (row.get("result_json") or {}).get("data") or {}
            stamp = datetime.now(timezone.utc).isoformat()
        else:
            stamp, _, data = quote_read.verified_quote(
                row, caller.actor.actor_id, {**inputs, "invocation_id": invocation_id}, source=caller.channel,
                active_version=entry.active_version)
            elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if not -30 <= elapsed.total_seconds() <= 300:
                raise OrderError("本次试算已经过期，请重新查询。")
        result = {"invocation_id": invocation_id, "at": stamp, "binding": _binding(entry),
                  "accounts": accounts, "providers": project(data, failed=failed),
                  "volume_defaulted": (data.get("request") or {}).get("volume_defaulted") is True,
                  "volume": str((data.get("request") or {}).get("volume") or "")}
        await self.check(result)
        return result
