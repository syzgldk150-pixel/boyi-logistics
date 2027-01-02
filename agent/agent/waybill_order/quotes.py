"""One current Service V2 invocation, with account and generation bound to the offers."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import re
from uuid import uuid4

from agent.automation_plugins import read_progress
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


def _binding(entry):
    return canonical_sha256([entry.automation_id, entry.committed_generation, entry.package_sha256,
                             entry.project_config_version, entry.account_bindings_sha256])


class QuotePlugin:
    def __init__(self, policy):
        self.policy = policy

    def _instance(self):
        catalog = self.policy._plugin_catalog
        with catalog.read_scope():
            candidates = [e for e in catalog.list(include_disabled=False)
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

    async def fetch(self, caller, inputs, request_id, *, progress=None, original=None):
        entry, accounts = await asyncio.to_thread(self._instance)
        feishu = caller.channel == "feishu"
        if original is not None:
            if (caller.channel != "console" or entry.active_version != "1.1.2" or progress
                    or original["binding"] != _binding(entry) or original["accounts"] != accounts
                    or "yunda_pieces" not in inputs or "yunda_delivery" not in inputs):
                raise OrderError("韵达复核条件或账号已变更，请重新询价。")
        elif "yunda_pieces" in inputs or "yunda_delivery" in inputs:
            raise OrderError("请从原报价选中韵达后复核。")
        contribution = "command" if feishu else "quote"
        if contribution not in entry.current_enabled_entrypoints:
            raise OrderError("当前渠道的三平台报价入口未启用。")
        context = {"dynamic_inputs": inputs}
        if feishu:
            context.update(event_id=request_id, chat_id=caller.chat_id)
        async def invocation(invocation_id):
            row = await asyncio.to_thread(self.policy.direct_invocations.repository.get, invocation_id)
            if (not row or row["source"] != caller.channel or row["actor_id"] != caller.actor.actor_id
                    or row["automation_id"] != entry.automation_id or row["generation"] != entry.committed_generation
                    or row["plugin_id"] != entry.plugin_id or row["plugin_version"] != entry.active_version
                    or row["request_id"] != request_id
                    or row["arguments_json"] != inputs or row["invocation_id"] != invocation_id):
                raise OrderError("报价与当前请求或账号不匹配，请重新查询。")
            return row

        seen = {}

        async def publish(invocation_id, frame, observations):
            key, refs = frame["platform"], frame["refs"]
            if key not in CARRIERS or key in seen or not isinstance(refs, list):
                raise OrderError("本轮平台报价进度不完整。")
            row = await invocation(invocation_id)
            if row["status"] != "RUNNING":
                raise OrderError("报价已停止。")
            quote_read._original_request(row["arguments_json"], inputs, frame["request"])
            observed = {o["evidence_ref"]: o["operation"] for o in observations
                        if o.get("role") == key + "_quote" and not o.get("write_started")
                        and o.get("operation") in {"http.request", "account.context"} and o.get("evidence_ref")}
            provider = _provider(key, frame["result"], failed=False)
            if set(refs) != set(observed) or (provider["offers"] and "http.request" not in observed.values()):
                raise OrderError("本轮平台报价缺少原站查询凭证。")
            seen[key] = (invocation_id, provider)
            await progress({"invocation_id": invocation_id, "binding": _binding(entry), "accounts": accounts,
                            "providers": [provider], "volume_defaulted": frame["request"].get("volume_defaulted") is True,
                            "volume": frame["request"]["volume"]})

        listener = None
        if progress and not feishu and entry.active_version == "1.1.2":
            listener = ((entry.automation_id, entry.plugin_id, entry.active_version,
                         entry.committed_generation, "console", contribution), publish)
        token = read_progress.consumer.set(listener)
        try:
            receipt = await self.policy.invoke_trusted_and_wait(
                entry.automation_id, actor=caller.actor,
                entrypoint=AutomationEntrypoint.FEISHU if feishu else AutomationEntrypoint.CONSOLE,
                contribution_id=contribution, request_id=request_id,
                idempotency_key=f"order:{caller.channel}:{request_id}",
                trusted_context=context, expected_automation_generation=entry.committed_generation,
                expected_project_configuration_version=entry.project_config_version, timeout_seconds=120)
        finally:
            read_progress.consumer.reset(token)
        if not receipt or receipt.get("running"):
            raise OrderError("本次报价仍未完成，请稍后重新查询。")
        invocation_id = receipt["invocation_id"]
        row = await invocation(invocation_id)
        failed = row["status"] == "FAILED"
        if failed and original is not None:
            raise OrderError("韵达未返回有效的本票复核价，请核对资料、覆盖范围及账号状态。")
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
        if original is not None:
            await self.check(original)
            row = data["yunda"]
            provider = _provider("yunda", row, failed=False)
            if len(provider["offers"]) != 1:
                raise OrderError("韵达未能核实唯一的本票复核价。")
            offer, raw = provider["offers"][0], row["quotes"][0]
            if (offer["delivery"] != inputs["yunda_delivery"] or offer["scope"] != "ticket"
                    or not offer["site"] or type(raw.get("pieces")) is not int
                    or raw["pieces"] != inputs["yunda_pieces"] or parse_decimal(raw["chargeable_weight"]) <= 0):
                raise OrderError("韵达复核与本票件数、送货方式或网点不符。")
            return {"invocation_id": invocation_id, "at": stamp, "pieces": raw["pieces"],
                    "amount": offer["amount"], "site": offer["site"], "delivery": offer["delivery"],
                    "surcharges": offer["surcharges"], "details": provider["details"],
                    "chargeable_weight": raw["chargeable_weight"]}
        result = {"invocation_id": invocation_id, "at": stamp, "binding": _binding(entry),
                  "can_recheck_yunda": entry.active_version == "1.1.2" and not failed,
                  "accounts": accounts, "providers": project(data, failed=failed),
                  "volume_defaulted": (data.get("request") or {}).get("volume_defaulted") is True,
                  "volume": str((data.get("request") or {}).get("volume") or "")}
        if not failed:
            for provider in result["providers"]:
                prior = seen.get(provider["platform"])
                if prior:
                    # Preserve offer handles only for exactly the same verified result.
                    for new, old in zip(provider["offers"], prior[1]["offers"]):
                        new["id"] = old["id"]
                    if prior != (invocation_id, provider):
                        raise OrderError("平台返回与先前显示的报价不一致，请重新查询。")
        await self.check(result)
        return result
