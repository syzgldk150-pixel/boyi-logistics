"""Console-only operations and the isolated single-device WebSocket."""

import asyncio
import base64
import logging
import re
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from pymysql.err import IntegrityError

from agent.api_contracts import EnvelopedRoute
from shared.contracts import api_failure, api_success
from shared.redaction import redact_text
from shared.identity_routes import voice_permission
from .dialogue import Dialog, organize, private_text
from .policy import Settings, Knowledge, PHONE, bill, utc
from .store import decode, uid

log = logging.getLogger(__name__)


def edit(service, actor, op, data):
    store = service.store
    key = data.get("id", "")
    with store.tx() as tx:
        cfg, book, rev, published = tx.config(True)
        if op == "version":
            return decode(tx.one("SELECT body FROM voice_versions WHERE id=%s", key)["body"])
        if op == "draft":
            draft = Knowledge.model_validate(data["knowledge"])
            key = uid()
            tx.run(
                "INSERT INTO voice_versions(id,body,author,created) VALUES(%s,%s,%s,%s)",
                key,
                draft.model_dump_json(),
                actor,
                utc(),
            )
        elif op in ("settings", "publish"):
            if rev != data.get("revision"):
                raise ValueError("页面已过期，请刷新")
            if op == "settings":
                cfg = Settings.model_validate(data["config"])
            else:
                book = Knowledge.model_validate(
                    decode(tx.one("SELECT body FROM voice_versions WHERE id=%s", key)["body"])
                )
                book.message()
                published = key
                tx.run("UPDATE voice_versions SET reviewer=%s,reviewed=%s WHERE id=%s", actor, utc(), key)
            if cfg.incoming or cfg.outbound or cfg.sms:
                if not published:
                    raise ValueError("须先审核发布对客知识")
                book.message()
            if cfg.incoming or cfg.outbound:
                if not service.console_url.startswith("https://"):
                    raise ValueError("请先配置飞书提醒使用的 HTTPS 后台地址")
                if not cfg.notify_id or not service.speech.ready or not service.vault.ready or not service.online:
                    raise ValueError("请先配置提醒人、录音、语音并连接设备")
            if cfg.outbound and (not cfg.sms or not cfg.account):
                raise ValueError("请先选择业务账号并开启短信授权")
            tx.run(
                "UPDATE voice_settings SET revision=revision+1,settings=%s,published=%s WHERE id=1",
                cfg.model_dump_json(),
                published,
            )
            tx.run(
                "UPDATE voice_batches SET state='PAUSED',reason='配置已变化，请停止并重新生成' WHERE state='RUNNING'"
            )
        elif op == "link":
            tx.one("SELECT id FROM voice_calls WHERE id=%s", key)
            tx.links(key, [bill(data["bill"])])
        elif op == "callback":
            row = tx.one(
                """SELECT c.phone FROM voice_calls c JOIN voice_followups f ON f.call_id=c.id
                         WHERE c.id=%s AND f.owner_id=%s AND f.state='CLAIMED' FOR UPDATE""",
                key,
                actor,
            )
            if not PHONE.fullmatch(row["phone"]) or tx.blocked(row["phone"]):
                raise ValueError("号码未知或已停止联系")
            tx.audit(actor, op, key)
            return {"phone": row["phone"]}
        elif op == "block":
            call = tx.one("SELECT phone,direction FROM voice_calls WHERE id=%s", key)
            phone = call["phone"]
            if call["direction"] == "TRIAL":
                raise ValueError("测试通话不能加入正式屏蔽名单")
            if not PHONE.fullmatch(phone):
                raise ValueError("没有可屏蔽的手机号码")
            tx.run("INSERT IGNORE INTO voice_blocklist VALUES(%s,'员工停止联系',%s)", phone, utc())
        elif op == "hold":
            if type(data.get("hold")) is not bool:
                raise ValueError("请选择保留状态")
            if not tx.run("UPDATE voice_recordings SET hold=%s WHERE id=%s AND deleted IS NULL", data["hold"], key):
                raise ValueError("录音不可用或状态未变化")
        elif op in ("claim", "finish"):
            current = tx.one("SELECT * FROM voice_followups WHERE call_id=%s FOR UPDATE", key)
            if current["state"] in ("WAITING", "DONE") or current["owner_id"] not in (None, actor):
                raise ValueError("当前待办不可操作或已被认领")
            result = private_text(str(data.get("result", "")).strip())[:500]
            if op == "finish" and not result:
                raise ValueError("请填写处理结果")
            tx.run(
                "UPDATE voice_followups SET state=%s,owner_id=%s,result_text=%s WHERE call_id=%s",
                "DONE" if op == "finish" else "CLAIMED",
                actor,
                result,
                key,
            )
        elif op == "check":
            pass
        else:
            raise ValueError("不支持该操作")
        tx.audit(actor, op, key or "primary")
    return {"id": key}


async def action(s, actor, op, data):
    key = data.get("id", "")
    if not isinstance(key, str) or (key and not re.fullmatch("[a-f0-9]{32}", key)):
        raise ValueError("记录编号无效")
    if op in {"pair", "revoke", "devices"}:
        async with s.trial.lock:
            if op == "devices":
                return await asyncio.to_thread(s.trial.device)
            result = await asyncio.to_thread(s.trial.edit, op, actor)
            if op == "revoke" and s.trial.ws:
                s.trial.last = 0
                await s.trial.ws.close()
            return result
    if op == "status":
        q = data.get("bill", "").strip()
        if q:
            q = bill(q)[1]
        status = await asyncio.to_thread(s.store.status, q)
        return {**status, "device": s.device()}
    if op == "accounts":
        return {"accounts": await asyncio.to_thread(s.accounts)}
    if op == "settings":
        updated = Settings.model_validate(data["config"])
        if updated.account and updated.account not in {a["id"] for a in await asyncio.to_thread(s.accounts)}:
            raise ValueError("业务账号已停用或不存在，请重新选择")
    if op == "signal":
        return s.device()
    if op == "preview":
        return {"id": await s.preview(actor)}
    if op == "organize":
        if not 1 <= len(data["text"]) <= 2000:
            raise ValueError("请填写 1 至 2000 字业务说明")
        return await organize(s.gateway, data["text"], actor)
    if op == "labtry":
        lab = s.trial.lab
        if not lab:
            raise ValueError("请先连接本地 MaxKB 试问工作站")
        return await lab.trial(data)
    if op == "try":
        dialog = Dialog(Knowledge.model_validate(data["knowledge"]), s.gateway, None, "trial")
        result = await dialog.answer(data["text"][:500])
        return {"reply": result.text, "action": result.action}
    if op == "play":
        return await asyncio.to_thread(s.vault.get, s.store, key, actor)
    if op == "upload":
        cfg, _, _, _ = await asyncio.to_thread(s.store.config)
        raw = base64.b64decode(data["audio"], validate=True)
        return {"id": await asyncio.to_thread(s.vault.put, s.store, key, raw, cfg.retain_days, "MANUAL", actor)}
    if op in ("confirm", "pause", "resume", "stop", "redial", "sms"):
        req = data.get("request_id", "")
        if not re.fullmatch("[a-f0-9]{32}", req):
            raise ValueError("请使用本次操作的唯一请求编号")
        if op == "sms":
            await s.sms(key, actor, req)
        elif op == "redial":
            row = await asyncio.to_thread(s.follow_item, key, actor)
            await s.dial(row, actor, req, previous=key)
        else:
            if op in ("confirm", "resume"):
                cfg, book, _, _ = await asyncio.to_thread(s.store.config)
                s.ready(cfg, book)
                if s.worker and not s.worker.done():
                    raise ValueError("正在停止上一批，请稍后重试")
            if op == "confirm":
                ids = data["ids"]
                if not isinstance(ids, list) or not all(
                    isinstance(i, str) and re.fullmatch("[a-f0-9]{32}", i) for i in ids
                ):
                    raise ValueError("勾选记录格式错误")
                await asyncio.to_thread(s.store.start, key, ids, actor, req)
            else:
                await asyncio.to_thread(s.control, op, key, actor, req)
            if op in ("confirm", "resume"):
                s.launch(key, actor)
            elif s.batch == key:
                s.batch = None
        return {"accepted": True}
    if op == "check":
        await s.send("CHECK")
    result = await asyncio.to_thread(edit, s, actor, op, data)
    if op == "publish" and s.trial.lab and s.trial.lab.version != key:
        # The publish has committed. A failed socket write must not prompt a second publish.
        s.background(s.trial.lab.pause("知识已重新发布，请同步后手动开启"))
    return result


def router(admin, access):
    routes = APIRouter(route_class=EnvelopedRoute)

    @routes.post("/internal/v1/admin/ai-service/{operation}")
    async def manage(operation: str, request: Request, data: dict):
        principal = admin(request)
        required = voice_permission(request.url.path)
        if not await asyncio.to_thread(access, principal, "ai_service:view") or (
            required != "ai_service:view" and not await asyncio.to_thread(access, principal, required)
        ):
            return JSONResponse(api_failure("FORBIDDEN", "没有客服访问权限"), 403)
        try:
            return api_success(await action(request.app.state.voice, principal.actor_id, operation, data))
        except (ValidationError, KeyError, TypeError, AttributeError, IntegrityError):
            return JSONResponse(api_failure("INVALID_INPUT", "内容不完整、重复提交或格式错误，请检查后刷新。"), 422)
        except ValueError as exc:
            return JSONResponse(api_failure("VOICE_BLOCKED", redact_text(str(exc))[:160]), 409)
        except Exception as exc:
            log.warning("voice request failed: %s", type(exc).__name__)
            return JSONResponse(
                api_failure("VOICE_UNAVAILABLE", "客服服务或数据来源暂不可用，请核实设备及账号状态。"), 503
            )

    @routes.websocket("/voice/v1/local")
    async def workstation(websocket: WebSocket):
        await websocket.app.state.voice.trial.connect(websocket)

    @routes.websocket("/voice/v1/device")
    async def device(websocket: WebSocket):
        await websocket.app.state.voice.connect(websocket)

    return routes
