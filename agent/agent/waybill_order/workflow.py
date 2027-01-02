"""Versioned order actions shared by the Console page and bound native Feishu cards."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import re
from time import time
from uuid import uuid4

from agent.boyi_mcp import transport
from agent.waybill_order.benchmark import compare, summarize
from agent.waybill_order.carrier import NotIssued, check_receipt, price_terms, request_for
from agent.waybill_order.contract import CARRIERS, LABELS, REQUIRED, OrderError, browser_fields, clean_fields, draft_state, quote_inputs, verify_fields
from agent.waybill_order.quotes import selected_offer
from agent.waybill_order.store import CHANGED, ManualConflict
from agent.waybill_order.text import message_fields, needs_payment_review
from shared.automation_project_authorization import canonical_sha256
from shared.waybill_links import split_manual_weight_volume

EDITABLE = frozenset({"draft", "quoted", "selected", "inquiry", "failed"})
LOCKED = frozenset({"submitting", "unknown", "link_pending", "issued"})
REPRICE = "开单价或计费条件发生变化，未向平台提交。请核对新明细后重新确认。"
UNKNOWN = "平台可能已受理。请核对原单，不能重新提交。"
SUBMIT_TIMEOUT = 45
BLOCKED = {
    "ronghui": "融辉尚未核实领号、最终计价与出单回读，只可询价。",
    "yunda": "韵达尚未核实电子单号和保存后的主单回读，只可询价。",
    "best": "百世尚未核实正式上传和主单号回读，只可询价。",
}


def _is_inquiry(state):
    return state.get("kind") == "inquiry"


def _editable(state):
    if state["phase"] in EDITABLE:
        return
    if state["phase"] in {"quoting", "checking"} and time() - state["busy_at"] > 180:
        # Before submit the next CAS must still win. Never unlock a possibly applied write.
        return
    raise OrderError("当前正在处理或已经提交，请先查看出单状态。")


def _fresh(state, phase, message=""):
    return {**state, "final": {}, "recheck": {}, "round": "", "progress_from": 0, "phase": phase, "message": message, "selected": "", "quote": {}, "busy_at": time()}


def _review_reason(state):
    if (state.get("financial_review") or state.get("manual_review") or state.get("source_review")
            or any(needs_payment_review(state["fields"].get(k)) for k in ("remark", "payment_method", "delivery_method"))):
        return "本票可能涉及代收、到付、保价或垫付，请人工核对。可询价，不能按普通报价出单。"
    return ""


def _verify(state, offer):
    if reason := _review_reason(state):
        raise OrderError(reason)
    verify_fields(state["fields"], offer)


def _can_recheck(state, offer):
    fields = state["fields"]
    return (offer["platform"] == "yunda" and state["quote"].get("can_recheck_yunda") is True
            and not fields.get("receipt_required") and fields.get("delivery_method")
            and fields.get("payment_method") in {"寄付", "现付"} and fields.get("destination_site")
            and bool(re.fullmatch(r"[1-9][0-9]{0,5}", fields.get("quantity_lines", ""))))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Workflow:
    def __init__(self, store, quotes, carriers, authorize, ocr, *, download=None):
        self.store, self.quotes, self.carriers = store, quotes, carriers
        self.authorize, self.ocr, self.download = authorize, ocr, download

    async def _commit(self, caller, state, step, request_id):
        return await asyncio.to_thread(self.store.commit, caller, state, step, request_id)

    def view(self, state):
        quote = state.get("quote") or {}
        result = {k: state.get(k) for k in ("id", "version", "phase", "fields", "selected", "message", "kind",
                                           "manual_id", "confirmed_at", "recognition", "changed", "financial_review")}
        result.update({k: quote[k] for k in ("at", "providers", "volume", "volume_defaulted") if k in quote})
        result["round"] = state.get("round", "")
        result["missing"] = [LABELS[k] for k in REQUIRED if not state["fields"].get(k)]
        result["review_reason"] = _review_reason(state)
        result["from_codex"] = (state.get("origin") or {}).get("channel") == "mcp"
        result["manual_number"] = state.get("manual_number", "")
        result["can_estimate"] = False
        result["can_confirm"] = False
        result["prefill_platform"] = ""
        result["blocked"] = ""
        result["editable"] = (state["phase"] in EDITABLE or state["phase"] == "quoting" or (
            state["phase"] in {"quoting", "checking"} and time() - state["busy_at"] > 180))
        if state.get("receipt"):
            receipt = state["receipt"]
            result["receipt"] = {k: receipt[k] for k in ("platform", "number", "system_price")}
            if receipt.get("price_changed"):
                result["changed"] = True
                result["message"] += (f" 查回的系统价为 ¥{receipt['system_price']}，与确认价 ¥{receipt['confirmed_price']}"
                                      " 不一致，请人工核对，勿重复开单。")
        if state["phase"] == "selected":
            selected = selected_offer(quote, state["selected"])
            try:
                _verify(state, selected)
            except OrderError as exc:
                result["blocked"] = str(exc)
            else:
                try:
                    browser_fields(state)
                except OrderError:
                    pass
                else:
                    result["prefill_platform"] = selected["platform"]
                if selected["platform"] not in self.carriers:
                    result["blocked"] = BLOCKED[selected["platform"]]
                    if _can_recheck(state, selected):
                        result["can_recheck"] = True
                        result["blocked"] = "韵达按标准快运、正常货物、现金复核，尚未开放正式提交。"
                        check = state.get("recheck")
                        if check:
                            result["recheck"] = {k: check[k] for k in (
                                "pieces", "amount", "details", "surcharges", "site", "delivery", "chargeable_weight")}
                    elif selected["platform"] == "yunda" and quote.get("can_recheck_yunda"):
                        result["blocked"] = "韵达复核限单行件数、无回单的普通货物，请核对到达站、送货方式和结算方式。"
                elif not all(state["fields"].get(k) for k in ("delivery_method", "payment_method", "destination_site")):
                    result["blocked"] = "请先填好到达站、送货方式和结算方式。"
                else:
                    result["can_estimate"] = True
                    final = state.get("final")
                    if final and final["fingerprint"] == request_for(state, selected).fingerprint:
                        result["final"] = {k: final[k] for k in (
                            "amount", "details", "surcharges", "site", "chargeable_weight")}
                        result["can_confirm"] = True
        return result

    async def _start(self, caller, params, request_id):
        origin = caller.source if caller.channel == "feishu" else {}
        state = draft_state(params["fields"], origin=origin, financial_review=params.get("financial_review", False),
                            manual_id=params.get("manual_id"))
        if origin:
            state["binding"] = canonical_sha256([caller.actor.actor_id, caller.chat_id])
        return await asyncio.to_thread(self.store.create, caller, state, request_id)

    async def _merge_quote(self, caller, committed, request_id, *, partial=None, result=None, message=""):
        # The previous commit is a valid CAS base for this round. Only a
        # concurrent save, selection or replacement requires another read.
        for attempt in range(8):
            state = (await asyncio.to_thread(self.store.read, caller, committed["id"])
                     if attempt else dict(committed))
            if state.get("round") != request_id or state["phase"] != "quoting":
                return state
            if partial:
                provider, = partial["providers"]
                rows = {p["platform"]: p for p in state["quote"].get("providers", [])}
                rows[provider["platform"]] = provider
                state["quote"] = {**partial, "providers": [rows[k] for k in CARRIERS if k in rows]}
                step = "price_" + provider["platform"]
            else:
                step = "quoted"
                state.update(quote=result or {}, message=message, changed=bool(message))
                if not any(o["id"] == state["selected"] for p in state["quote"].get("providers", [])
                           for o in p["offers"]):
                    state["selected"] = ""
                state["phase"] = ("inquiry" if _is_inquiry(state) else "failed" if not result else
                                  "selected" if state["selected"] else "quoted")
            try:
                return await self._commit(caller, state, step, request_id)
            except OrderError as exc:
                if str(exc) != CHANGED:
                    raise
        raise OrderError(CHANGED)

    async def _quote(self, caller, state, request_id, service="", *, message=""):
        inputs = quote_inputs(state["fields"], trial=_is_inquiry(state), service=service)
        state = _fresh(state, "quoting")
        state.update(round=request_id, progress_from=state["version"] + 1, changed=False)
        state = await self._commit(caller, state, "quote", request_id)

        async def progress(partial):
            nonlocal state
            state = await self._merge_quote(caller, state, request_id, partial=partial)

        try:
            current = await self.quotes.fetch(caller, inputs, request_id,
                                              progress=progress if caller.channel == "console" else None)
            if current["volume_defaulted"] and not _is_inquiry(state):
                raise OrderError("开单必须核实实际体积。")
        except Exception as exc:
            message = str(exc) if isinstance(exc, OrderError) else "三家报价未完成，请检查插件、账号或网络后重新查询。"
            current = None
        if state.get("round") != request_id:
            # A previous progress update already observed a replacement. Return its latest view.
            return await asyncio.to_thread(self.store.read, caller, state["id"])
        return await self._merge_quote(caller, state, request_id, result=current, message=message)

    async def _recognize(self, caller, state, params, request_id):
        convert = params["action"] == "convert"
        if convert and (caller.channel != "feishu" or not _is_inquiry(state)):
            raise OrderError("请从原私聊询价卡转为开单。")
        if not convert and caller.channel != "console":
            raise OrderError("请从本人私聊询价卡转为开单。")
        if convert and "fields" in params:
            values = clean_fields(params["fields"])
            if set(values) - {"receiver_address", "weight_kg", "volume_m3"}:
                raise OrderError("图片询价只填写收件地址、重量和体积。")
            state["fields"] = values
        engine = await asyncio.to_thread(self.store.engine)
        origin = state.get("origin")
        # Reserve once and record the chosen model before any download or network call.
        recognition = {"engine": engine, "model": self.ocr.model(engine), "status": "running"}
        state = {**_fresh(state, "draft", "图片识别中，手工修改优先。"), "kind": "order", "recognition": recognition}
        # Discard one-use photo references, but keep the non-PII handoff digest
        # so the owner can still open or reconcile the original Codex link.
        if (origin or {}).get("channel") != "mcp":
            state.pop("origin", None)
        state = await self._commit(caller, state, "convert" if convert else "recognize", request_id)
        try:
            if convert:
                image = await asyncio.to_thread(self.download, origin["message_id"], origin["image_key"])
            else:
                image = await asyncio.to_thread(self.ocr.decode, params["image"])
            result = await asyncio.to_thread(self.ocr.recognize, engine, image)
            identified = clean_fields(result.fields)
            # Verified inputs always win. No late OCR write can cross a version update.
            state = _fresh(state, "draft", result.warning or "请核对识别结果并补齐资料。")
            state.update(fields={**identified, **state["fields"]},
                         source_review=state.get("source_review", False) or result.payment_review,
                         recognition={"engine": engine, "model": result.model,
                                      "status": "done", "uncertain": list(result.uncertain),
                                      "suggested": sorted(identified.keys() - state["fields"].keys())})
        except Exception as exc:
            warning = str(exc) if isinstance(exc, OrderError) else "未能识别原图，请核对后手填或重新上传。"
            state = _fresh(state, "draft", warning)
            state["recognition"] = {**recognition, "status": "failed"}
        return await self._commit(caller, state, "recognized", request_id)

    async def _save_boyi(self, caller, state, manual, request_id, *, confirming=False):
        if caller.channel != "console" or state.get("manual_id") or _is_inquiry(state):
            raise OrderError("请核对本票已有的博益单，不能重复保存。")
        if not confirming:
            if state["phase"] != "quoting":
                _editable(state)
            measures = split_manual_weight_volume(manual["weight_volume"])
            if measures is None:
                raise OrderError("请核对本票重量和体积。")
            fields = {k: manual[k] for k in LABELS if k in manual}
            fields.update(weight_kg=measures[0], volume_m3=measures[1],
                          receipt_required=manual["receipt_required"] == "1")
            state = _fresh(state, "draft", "已保存博益单，未向平台提交。")
            state.update(fields=clean_fields(fields))
        # BY number allocation, full insertion, readback and draft binding are
        # one local transaction. Its commit must return before any platform write.
        return await asyncio.to_thread(self.store.commit, caller, state, "save_boyi", request_id, manual=manual)

    async def _price(self, caller, state, params, request_id):
        if caller.channel != "console":
            raise OrderError("请在本人博益后台核对开单价并确认。")
        if state["phase"] != "selected" or state["selected"] != params["offer"] or _is_inquiry(state):
            raise OrderError("请在本票最新报价中选择方案后由本人确认。")
        offer = selected_offer(state["quote"], state["selected"])
        _verify(state, offer)
        key = offer["platform"]
        port = self.carriers.get(key)
        recheck = port is None and params["action"] == "estimate" and _can_recheck(state, offer)
        if port is None and not recheck:
            raise OrderError(BLOCKED[key])
        if not all(state["fields"].get(k) for k in ("delivery_method", "payment_method", "destination_site")):
            raise OrderError("请先填好到达站、送货方式和结算方式。")
        confirming = params["action"] == "confirm"
        if confirming:
            if not state.get("final"):
                raise OrderError("请先按本票实际资料核价。")
            if bool(state.get("manual_id")) == ("manual" in params):
                raise OrderError("请核对本票对应的博益单或完整录入表单。")
        state.update(phase="checking", busy_at=time(), attempt=str(uuid4()), message="正在核对所选平台开单价。")
        state = await self._commit(caller, state, "checking", request_id)
        try:
            await self.quotes.check(state["quote"])
            if recheck:
                fields = state["fields"]
                inputs = dict(quote_inputs(fields), yunda_pieces=int(fields["quantity_lines"]),
                              yunda_delivery=offer["delivery"])
                check = await self.quotes.fetch(caller, inputs, request_id, original=state["quote"])
                if check["site"] != offer["site"] or check["delivery"] != offer["delivery"]:
                    raise OrderError("韵达网点或送货方式已变化，请重新查询三家报价。")
                await self.authorize(caller, "estimate")
                state.update(phase="selected", final={}, recheck=check, changed=False,
                             message="韵达已按本票件数复核，未领号、未提交。",
                             progress_from=state["version"] + 1)
                return await self._commit(caller, state, "estimate", request_id)
            request = request_for(state, offer)
            estimate = await asyncio.wait_for(port.final_price(request), timeout=30)
            terms = price_terms(request, estimate)
            await self.quotes.check(state["quote"])
            await self.authorize(caller, params["action"])
            if not confirming or state["final"] != terms:
                state.update(phase="selected", final=terms, changed=confirming,
                             message=REPRICE if confirming else "请核对本票开单价、计费明细和加收提示。",
                             progress_from=state["version"] + 1)
                return await self._commit(caller, state, "estimate", request_id)
        except Exception as exc:
            warning = str(exc) if isinstance(exc, OrderError) else "本次核价或账号复核失败，未向平台提交。"
            return await self._commit(caller, _fresh(state, "failed", warning), "blocked", request_id)

        if not state.get("manual_id"):
            state["print_after_link"] = params.get("auto_print") is True
            try:
                state = await self._save_boyi(caller, state, params["manual"], request_id, confirming=True)
            except Exception:
                # A lost commit reply must not lead to submission. The prior
                # revision CAS cannot overwrite an already committed binding.
                return await self._commit(caller, _fresh(state, "failed",
                    "博益单未核实，未向平台提交。请刷新本票核对保存记录。"), "blocked", request_id)
        if not state.get("manual_id") or not state.get("manual_number"):
            raise OrderError("未取得正式博益单号，未向平台提交。")
        request = request_for(state, offer)
        try:
            await self.authorize(caller, "confirm")
            await self.quotes.check(state["quote"])
        except Exception:
            return await self._commit(caller, _fresh(state, "failed",
                "博益单已保存，账号或权限复核未通过，未向平台提交。"), "blocked", request_id)
        state.update(phase="submitting", changed=False, message=UNKNOWN, confirmed_at=_now(), busy_at=time(),
                     estimate_ref=canonical_sha256(estimate.reference))
        try:
            state = await self._commit(caller, state, "submit", request_id)
        except ManualConflict as exc:
            state.pop("confirmed_at", None)
            return await self._commit(caller, _fresh(state, "failed", str(exc)), "blocked", request_id)
        try:
            number = await asyncio.wait_for(port.submit(request, estimate), timeout=SUBMIT_TIMEOUT)
            if not isinstance(number, str) or not number or transport._main_bill(key, number) != number:
                raise ValueError
        except NotIssued as exc:
            if not exc.verified(request):
                return await self._commit(caller, {**state, "phase": "unknown"}, "uncertain", request_id)
            state["rejection_ref"] = canonical_sha256(exc.reference)
            state.pop("confirmed_at", None)
            return await self._commit(caller, _fresh(state, "failed",
                "平台确认未出单且无待处理单号。博益单已保留，可重新询价。"), "rejected", request_id)
        except Exception:
            return await self._commit(caller, {**state, "phase": "unknown"}, "uncertain", request_id)
        state = await self._commit(caller, {**state, "reported_number": number, "phase": "unknown"},
                                   "reported", request_id)
        return await self._reconcile(caller, state, request_id)

    async def _reconcile(self, caller, state, request_id):
        if state["phase"] == "issued":
            return state
        if state["phase"] not in LOCKED:
            raise OrderError("这票还没有提交记录。")
        if state["phase"] == "submitting" and time() - state["busy_at"] <= SUBMIT_TIMEOUT + 5:
            # A simultaneous status request must not overwrite a live submit's returned number.
            return {**state, "message": "正在等待平台返回主单号，请稍后核对原单。"}
        if state["phase"] != "link_pending":
            request = request_for(state, selected_offer(state["quote"], state["selected"]))
            port = self.carriers.get(request.platform)
            if port is None:
                raise OrderError("该平台查回入口不可用，请保留现有记录，不要重复提交。")
            number = state.get("reported_number")
            try:
                found = await asyncio.wait_for(port.lookup(request, number), timeout=45)
                receipt = check_receipt(request, found, number, state["final"]["amount"])
                if receipt["evidence"] == state["estimate_ref"]:
                    raise OrderError("平台查回缺少独立凭证。")
            except Exception:
                return await self._commit(caller, {**state, "phase": "unknown", "message": UNKNOWN},
                                          "unverified", request_id)
            phase = "link_pending" if state["manual_id"] else "issued"
            state = await self._commit(caller, {**state, "receipt": receipt, "phase": phase,
                                      "message": "平台已出单，等待核对本地关联。" if state["manual_id"] else "已查回平台主单。"},
                                       "verified", request_id)
        if state["phase"] == "link_pending":
            try:
                await asyncio.to_thread(self.store.link, caller, state)
            except Exception:
                return await self._commit(caller, {**state, "message": "平台已出单，本地关联未完成，请核对原博益单。"},
                                          "link_failed", request_id)
            state = await self._commit(caller, {**state, "phase": "issued", "message": "已关联原博益单。"},
                                       "linked", request_id)
        return state

    async def run(self, caller, params, request_id):
        action = params["action"]
        await self.authorize(caller, action)
        if action == "parse_text":
            if caller.channel != "console":
                raise OrderError("请在本人后台粘贴客户消息。")
            return message_fields(params["text"])
        if action == "list":
            recent = await asyncio.to_thread(self.store.recent, caller)
            return {"items": [{"id": row["id"], "phase": row["phase"], "version": row["version"],
                               "number": row.get("receipt", {}).get("number", ""),
                               "from_codex": (row.get("origin") or {}).get("channel") == "mcp",
                               "recipient": row["fields"].get("receiver_name", ""),
                               "goods": row["fields"].get("goods_name_lines", "")} for row in recent]}
        if action == "report":
            if caller.channel != "console" or not caller.super_admin:
                raise OrderError("仅后台超级管理员可汇总识别评测。")
            return {"results": summarize(params["records"])}
        if action == "compare":
            if not (caller.channel == "console" and caller.super_admin and params.get("approved_sample") is True):
                raise OrderError("仅后台超级管理员可对比已授权的脱敏样本。")
            if not all(self.ocr.available(k) for k in ("qwen", "paddle")):
                raise OrderError("请先配置两套识别引擎，再使用同一张脱敏图片对比。")
            image = await asyncio.to_thread(self.ocr.decode, params["image"])
            return await asyncio.to_thread(compare, self.ocr, image, params["fields"], params["group"], params["split"])
        if action in {"settings", "switch"}:
            if caller.channel != "console":
                raise OrderError("请从后台管理识别引擎。")
            if action == "switch":
                if not self.ocr.available(params["engine"]):
                    raise OrderError("所选模型尚未配置，未修改当前引擎。")
                await asyncio.to_thread(self.store.set_engine, caller, params["engine"])
            return {"engine": await asyncio.to_thread(self.store.engine), "admin": caller.super_admin,
                    "engines": self.ocr.options()}
        if action == "start":
            return self.view(await self._start(caller, params, request_id))
        if action == "open" and (caller.channel != "feishu" or not caller.message_id):
            raise OrderError("请从本人私聊中的开单记录继续。")
        state = await asyncio.to_thread(self.store.read, caller, params["id"])
        if caller.channel == "feishu":
            if (state.get("binding") and state["binding"] != canonical_sha256([caller.actor.actor_id, caller.chat_id])):
                raise OrderError("请使用发起本票的原飞书私聊。")
            if caller.message_id:
                await asyncio.to_thread(self.store.check_card, caller, state["id"],
                                        "index" if action == "open" else "order")
            elif not caller.source or action not in {"status", "quote"}:
                raise OrderError("请使用本人原卡片完成操作。")
        if caller.channel != "feishu" and _is_inquiry(state):
            raise OrderError("图片询价须先由本人在原私聊转为开单。")
        if action in {"status", "open"}:
            return self.view(state)
        if action in {"save", "select", "save_boyi"} and caller.channel == "console":
            for _ in range(5):
                # Accept drift only across automatic progress from this round,
                # never across a second human edit, choice or new quotation.
                floor = (state.get("progress_from") if state["phase"] in {"quoting", "quoted", "selected"}
                         else None) or state["version"]
                if not floor <= params["version"] <= state["version"]:
                    raise OrderError(CHANGED)
                try:
                    if action == "save_boyi":
                        return self.view(await self._save_boyi(caller, state, params["manual"], request_id))
                    return await self._edit(caller, state, params, request_id)
                except OrderError as exc:
                    if str(exc) != CHANGED:
                        raise
                    state = await asyncio.to_thread(self.store.read, caller, params["id"])
            raise OrderError(CHANGED)
        if params["version"] != state["version"]:
            if action == "convert" and not _is_inquiry(state):
                return self.view(state)
            raise OrderError(CHANGED)
        if action == "prefill":
            if (caller.channel != "console" or not state.get("selected") or state["selected"] != params["offer"]
                    or state["phase"] != "selected"):
                raise OrderError("请先在本人后台核对最新资料和所选方案。")
            offer = selected_offer(state["quote"], state["selected"])
            _verify(state, offer)
            # Only verify local account bindings. Never reprice on an extension read.
            await self.quotes.check(state["quote"])
            await self.authorize(caller, action)
            latest = await asyncio.to_thread(self.store.read, caller, state["id"])
            if latest["version"] != state["version"]:
                raise OrderError(CHANGED)
            return {"id": state["id"], "version": state["version"], "offer": state["selected"],
                    "platform": offer["platform"], "fields": browser_fields(state)}
        if action == "save_boyi":
            raise OrderError("请从本人后台保存博益单。")
        if action in {"estimate", "confirm", "reconcile"}:
            result = (await self._reconcile(caller, state, request_id) if action == "reconcile"
                      else await self._price(caller, state, params, request_id))
            view = self.view(result)
            if (caller.channel == "console" and state["phase"] != "issued" and result["phase"] == "issued"
                    and result.get("print_after_link")):
                view["preview_id"] = result["manual_id"]
            return view
        return await self._edit(caller, state, params, request_id)

    async def _edit(self, caller, state, params, request_id):
        action = params["action"]
        streaming = state["phase"] == "quoting"
        if not (streaming and caller.channel == "console" and action in {"select", "save"}):
            _editable(state)
        state["progress_from"] = state["version"] + 1
        if action == "convert" and not _is_inquiry(state):
            return self.view(state)
        if action in {"recognize", "convert"}:
            if state.get("manual_id"):
                raise OrderError("本票已关联博益手工单，请从后台原单修改资料。")
            return self.view(await self._recognize(caller, state, params, request_id))
        if action in {"save", "quote"}:
            fields = clean_fields(params["fields"])
            if "financial_review" in params:
                state["financial_review"] = params["financial_review"]
            if _is_inquiry(state) and set(fields) - {"receiver_address", "weight_kg", "volume_m3"}:
                raise OrderError("图片询价只填写收件地址、重量和体积。")
            recognition = state.get("recognition") or {}
            if recognition.get("status") == "running":
                state["recognition"] = {**recognition, "status": "superseded"}
            elif recognition.get("status") == "done":
                # A corrected value is the operator's input, no longer an OCR suggestion.
                state["recognition"] = {
                    **recognition,
                    "suggested": [k for k in recognition.get("suggested", ())
                                  if fields.get(k) == state["fields"].get(k)],
                    "uncertain": [k for k in recognition.get("uncertain", ()) if not fields.get(k)],
                }
            if fields != state["fields"] or _review_reason(state):
                state.update(final={}, recheck={}, changed=False, message="")
            same_price = all(fields.get(k) == state["fields"].get(k)
                             for k in ("receiver_address", "weight_kg", "volume_m3"))
            state["fields"] = fields
            if action == "quote":
                return self.view(await self._quote(caller, state, request_id))
            if same_price and (streaming or state["phase"] in {"quoted", "selected"}):
                if state["selected"]:
                    picked = selected_offer(state["quote"], state["selected"])
                    mode = fields.get("delivery_method", "").replace("送货", "派送")
                    if mode and mode != picked["delivery"]:
                        state.update(selected="", phase="quoting" if streaming else "quoted")
                return self.view(await self._commit(caller, state, "save", request_id))
            edited = _fresh(state, "inquiry" if _is_inquiry(state) else "draft", "资料已保存，请重新查询报价。")
            edited["changed"] = False
            return self.view(await self._commit(caller, edited, "save", request_id))
        if action not in {"select", "service"} or not state.get("quote"):
            raise OrderError("请先查询三家最新报价。")
        quote = state["quote"]
        if action == "service":
            choices = [c for p in quote["providers"] if p["platform"] == "best"
                       for notice in p["notices"].values() for c in notice.get("choices", [])
                       if c["value"] == params["choice"]]
            if len(choices) != 1:
                raise OrderError("该服务不在本次原站返回的选项中。")
            return self.view(await self._quote(caller, state, request_id, params["choice"]))
        if _is_inquiry(state) or quote.get("volume_defaulted"):
            raise OrderError("请先转为开单并补齐实际体积。")
        offer = selected_offer(quote, params["offer"])
        if state["fields"].get("delivery_method") and state["fields"]["delivery_method"].replace("送货", "派送") != offer["delivery"]:
            raise OrderError("送货方式已变化，请修改录入资料后重新查询。")
        if streaming and time() - state["busy_at"] > 180:
            raise OrderError("本轮询价已超时，请重新查询。")
        await self.quotes.check(quote)
        await self.authorize(caller, "select")
        state.update(final={}, recheck={}, selected=offer["id"], phase="quoting" if streaming else "selected", changed=False, message="")
        return self.view(await self._commit(caller, state, "select", request_id))
