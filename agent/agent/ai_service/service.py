"""One online device, one explicitly approved batch, no automatic replay."""

import asyncio
import base64
import hmac
import logging
import re
import time
from datetime import datetime

from fastapi import WebSocketDisconnect
from .line import Call
from .workstation import Workstation
from .policy import LOCAL, PHONE, candidates, day_start, masked, utc
from .store import decode, encode, uid

log = logging.getLogger(__name__)


class Service:
    def __init__(
        self,
        store,
        *,
        gateway,
        source,
        track,
        vault,
        speech,
        device_key,
        notify,
        console_url,
        authorize,
        hold,
        accounts,
        workstation_access=None,
    ):
        self.accounts = accounts
        self.store, self.gateway, self.source, self.track = store, gateway, source, track
        self.vault, self.speech, self.device_key, self.notify = vault, speech, device_key, notify
        self.console_url, self.authorize, self.hold = console_url, authorize, hold
        self.socket = self.call = self.worker = None
        self.lock = asyncio.Lock()
        self.reader = None
        self.pending = set()
        self.bluetooth = self.busy = self.sms_ready = False
        self.last_seen = self.last_store = self.rate = 0
        self.last_error = ""
        self.batch = None
        self.trial = Workstation(self, workstation_access)

    def background(self, coro):
        task = asyncio.create_task(coro)
        self.pending.add(task)

        def done(t):
            self.pending.discard(t)
            if not t.cancelled() and t.exception():
                self.last_error = "客服后台任务中断，请查看待办并核实"
                log.warning("voice task failed: %s", type(t.exception()).__name__)

        task.add_done_callback(done)
        return task

    @property
    def online(self):
        return bool(self.socket and time.monotonic() - self.last_seen < 7)

    def device(self):
        return dict(
            connected=self.online,
            bluetooth=self.online and self.bluetooth,
            busy=bool(self.busy or self.call),
            sms_ready=self.online and self.sms_ready,
            rate=self.rate if self.online else 0,
            storage=self.vault.ready,
            speech=self.speech.ready,
            configured=len(self.device_key) >= 32,
            warning=self.last_error,
            waiting=any(c and c.waiting and not c.manual for c in (self.call, self.trial.call)),
            trial_online=self.trial.online,
            trial_busy=bool(self.trial.call),
            lab=self.trial.lab_status(),
        )

    async def send(self, msg):
        if not self.socket:
            raise ValueError("设备离线")
        await asyncio.wait_for(self.socket.send_text(msg), 2)

    def ready(self, cfg, book, *, sms=False):
        if self.hold() or not self.online or not self.bluetooth:
            raise ValueError("线路离线、蓝牙未连接或发布暂停")
        if not cfg.allowed():
            raise ValueError("当前不在允许联系时段")
        if sms:
            if not cfg.sms or not self.sms_ready:
                raise ValueError("短信未启用或手机权限不可用")
        else:
            if not cfg.outbound or not self.speech.ready or not self.vault.ready:
                raise ValueError("外呼未启用或语音、录音未配置")
            if not cfg.sms or not self.sms_ready:
                raise ValueError("请先启用本机短信并检查短信权限")
        book.message()

    async def fetch(self, cfg, *, manual=False):
        if not cfg.account:
            raise ValueError("请先在客服设置中选择业务账号")
        rows, stats = await asyncio.wait_for(self.source(cfg.account), 100)

        if stats.get("source_account") != cfg.account:
            raise ValueError("未签收清单与所选账号不符")

        def assemble():
            details = self.store.details([r["billNumberMain"] for r in rows])
            history, blocked = self.store.exclusions(include_history=not manual)
            return candidates(rows, stats, details, history, blocked)

        return await asyncio.to_thread(assemble)

    async def preview(self, actor):
        cfg, _, rev, _ = await asyncio.to_thread(self.store.config)
        try:
            data = await self.fetch(cfg)
            batch = await asyncio.to_thread(self.store.preview, data, actor, rev)
        except Exception:
            self.last_error = "名单获取失败，禁止使用旧名单，请核实业务账号和统计数据"
            await asyncio.to_thread(self.store.run, "UPDATE voice_batches SET state='EXPIRED' WHERE state='DRAFT'")
            raise
        self.last_error = ""
        return batch

    async def clock(self):
        if self.hold():
            return
        now = datetime.now(LOCAL).strftime("%H:%M")
        cfg, _, _, _ = await asyncio.to_thread(self.store.config)
        if now == "03:00" and self.vault.ready:
            await asyncio.to_thread(self.vault.expire, self.store)
        if cfg.account and now in cfg.generate:
            try:
                await self.preview("scheduler")
            except Exception:
                log.warning("voice pickup preview unavailable")

    def control(self, action, batch, actor, req):
        with self.store.tx() as tx:
            _, _, rev, _ = tx.config(True)
            row = tx.one("SELECT * FROM voice_batches WHERE id=%s FOR UPDATE", batch)
            if action == "resume" and (
                row["state"] != "PAUSED" or row["revision"] != rev or row["created"] < day_start()
            ):
                raise ValueError("批次已失效，请停止并重新生成")
            if action == "pause" and row["state"] != "RUNNING":
                raise ValueError("该批次未运行")
            if row["state"] not in ("PAUSED", "RUNNING"):
                raise ValueError("批次已结束")
            state = {"resume": "RUNNING", "pause": "PAUSED", "stop": "STOPPED"}[action]
            tx.run("UPDATE voice_batches SET state=%s,reason=NULL,approved_by=%s WHERE id=%s", state, actor, batch)
            tx.audit(actor, action, batch, req)

    async def pause(self, reason):
        self.last_error = reason
        await asyncio.to_thread(
            self.store.run, "UPDATE voice_batches SET state='PAUSED',reason=%s WHERE state='RUNNING'", reason
        )

    def launch(self, batch, actor):
        self.batch = batch
        if self.worker and not self.worker.done():
            return
        self.worker = self.background(self.dispatch(batch, actor))

    async def dispatch(self, batch, actor):
        try:
            while True:
                if self.batch != batch:
                    return
                if self.busy or self.call:
                    await asyncio.sleep(1)
                    continue
                row = await asyncio.to_thread(self.store.next_item, batch)
                if not row:
                    return
                await self.dial(row, actor, uid(), batch)
                await asyncio.sleep(2)
        except Exception:
            await self.pause("外呼条件变化或结果不确定，请核实后继续")

    @staticmethod
    def match(row, current):
        required = set(decode(row["bills"]))
        return any(
            not r["reason"]
            and r["phone"] == row["phone"]
            and r["recipient_hash"] == row["recipient_hash"]
            and required.issubset(r["bills"])
            for r in current
        )

    async def dial(self, row, actor, cid, batch=None, previous=None):
        cfg, book, rev, version = await asyncio.to_thread(self.store.config)
        self.ready(cfg, book)
        await self.speech.authorize()
        fresh = await self.fetch(cfg, manual=not batch)
        if not self.match(row, fresh):
            if not batch:
                raise ValueError("签收状态、号码或货物信息已变化，禁止重拨")
            await asyncio.to_thread(
                self.store.run,
                "UPDATE voice_items SET state='BLOCKED',reason='拨号前复核未通过' WHERE id=%s AND state='APPROVED'",
                row["id"],
            )
            return

        def reserve():
            if not self.authorize(actor):
                raise ValueError("操作权限已失效")
            with self.store.tx() as tx:
                if tx.config(True)[2] != rev:
                    raise ValueError("配置已更新")
                tx.contact_limit(row["phone"], cfg.limit)
                if batch:
                    b = tx.one("SELECT * FROM voice_batches WHERE id=%s FOR UPDATE", batch)
                    if (
                        b["state"] != "RUNNING"
                        or b["revision"] != rev
                        or b["created"] < day_start()
                        or b["approved_by"] != actor
                    ):
                        raise ValueError("该批次已暂停或失效")
                    if (
                        tx.run("UPDATE voice_items SET state='CALLING' WHERE id=%s AND state='APPROVED'", row["id"])
                        != 1
                    ):
                        raise ValueError("记录已处理")
                else:
                    checked = tx.follow_item(previous, actor)
                    if checked["id"] != row["id"]:
                        raise ValueError("待办与重拨单号不一致")
                    tx.run("UPDATE voice_items SET state='CALLING' WHERE id=%s", row["id"])
                    tx.run(
                        "UPDATE voice_followups SET state='DONE',owner_id=%s,result_text='已安排人工重拨' WHERE call_id=%s",
                        actor,
                        previous,
                    )
                tx.audit(actor, "dial", row["id"], cid)
                tx.run(
                    """INSERT INTO voice_calls(id,item_id,direction,phone,state,started,version_id,transcript)
                         VALUES(%s,%s,'OUT',%s,'DIALING',%s,%s,'[]')""",
                    cid,
                    row["id"],
                    row["phone"],
                    utc(),
                    version,
                )
                tx.links(cid, [("ronghui", n) for n in decode(row["bills"])])

        async with self.lock:
            self.ready(cfg, book)
            if self.busy or self.call:
                raise ValueError("线路忙，来电优先")
            await asyncio.to_thread(reserve)
            self.call = Call(self, cid, row["phone"], True, cfg, book, row["id"])
            try:
                await self.send(f"DIAL {cid} " + row["phone"])
            except Exception:
                await self.end("UNKNOWN")
                raise

    def follow_item(self, call, actor):
        with self.store.tx() as tx:
            return tx.follow_item(call, actor)

    async def sms(self, call, actor, req, manual=True):
        cfg, book, rev, published = await asyncio.to_thread(self.store.config)
        self.ready(cfg, book, sms=True)
        if not manual and self.call and (self.call.id != call or self.call.cfg.account != cfg.account):
            raise ValueError("通话期间账号已更换，暂停短信")
        if manual:
            item = await asyncio.to_thread(self.follow_item, call, actor)
            if not self.match(item, await self.fetch(cfg, manual=True)):
                raise ValueError("货物或联系方式已变化")
        body = book.message()

        def reserve():
            with self.store.tx() as tx:
                if tx.config(True)[2] != rev:
                    raise ValueError("配置已更新")
                row = tx.one(
                    "SELECT * FROM voice_calls WHERE id=%s AND direction='OUT' AND ended IS NOT NULL FOR UPDATE", call
                )
                if manual:
                    tx.follow_item(call, actor)
                elif row["version_id"] != published:
                    raise ValueError("通话期间网点信息发生变化，请人工核对")
                phone = row["phone"]
                if (not manual and not row["notified"]) or tx.blocked(phone) or not PHONE.fullmatch(phone):
                    raise ValueError("不符合短信发送条件")
                if tx.all(
                    """SELECT s.id FROM voice_sms s JOIN voice_calls c ON c.id=s.call_id
                            WHERE c.item_id=%s OR (c.phone=%s AND s.created>=%s)""",
                    row["item_id"],
                    phone,
                    day_start(),
                ):
                    raise ValueError("已发送或结果待核实，禁止重复发短信")
                tx.run(
                    "INSERT INTO voice_sms VALUES(%s,%s,%s,'PENDING',%s,%s,%s)", req, call, utc(), body, actor, utc()
                )
                tx.audit(actor, "sms", call, req)
                return phone

        self.ready(cfg, book, sms=True)
        phone = await asyncio.to_thread(reserve)
        try:
            await self.send(f"SMS {req} {phone} " + base64.b64encode(body.encode()).decode())
        except Exception:
            await self.receipt(req, "UNKNOWN")
            raise
        self.background(self.receipt_timeout(req))

    async def receipt_timeout(self, req):
        await asyncio.sleep(90)
        await self.receipt(req, "UNKNOWN")

    async def receipt(self, req, result):
        def save():
            with self.store.tx() as tx:
                if result not in ("SENT", "DELIVERED", "FAILED", "UNKNOWN"):
                    return
                rows = tx.all("SELECT * FROM voice_sms WHERE id=%s FOR UPDATE", req)
                if not rows:
                    return
                old = rows[0]["state"]
                if (
                    old in ("FAILED", "DELIVERED")
                    or (old == "SENT" and result != "DELIVERED")
                    or (result == "UNKNOWN" and old != "PENDING")
                ):
                    return
                tx.run("UPDATE voice_sms SET state=%s,updated=%s WHERE id=%s", result, utc(), req)
                if result in ("FAILED", "UNKNOWN"):
                    tx.task(rows[0]["call_id"], "短信失败或结果未知，请核对")

        await asyncio.to_thread(save)

    async def follow(self, cid, reason):
        def save():
            with self.store.tx() as tx:
                tx.task(cid, reason)

        await asyncio.to_thread(save)

    async def alert(self, call, reason, callback=False):
        label = "博益 AI 客服 · 测试来电" if call.local_audio else "博益 AI 客服"
        text = f"【{label}】{'回电待办' if callback else '紧急接管'} · {masked(call.phone)}\n{reason}\n{self.console_url}/modules/ai-service#tasks"
        try:
            ok = bool(
                call.cfg.notify_id
                and await asyncio.wait_for(
                    asyncio.shield(self.background(asyncio.to_thread(self.notify, call.cfg.notify_id, text))), 8
                )
            )
        except Exception:
            ok = False
        await asyncio.to_thread(
            self.store.run,
            "UPDATE voice_followups SET alert_state=%s WHERE call_id=%s",
            "SENT" if ok else "FAILED",
            call.id,
        )

    async def ring(self):
        async with self.lock:
            if self.call:
                return
            cfg, book, _, version = await asyncio.to_thread(self.store.config)
            cid = uid()
            await asyncio.to_thread(
                self.store.run,
                """INSERT INTO voice_calls(id,direction,phone,state,started,version_id,transcript)
                    VALUES(%s,'IN','','RINGING',%s,%s,'[]')""",
                cid,
                utc(),
                version,
            )
            self.call = Call(self, cid, "", False, cfg, book)
            self.call.rate = self.rate
            if cfg.incoming and self.speech.ready and self.vault.ready and version and not self.hold():
                try:
                    await self.speech.authorize()
                except ValueError:
                    self.last_error = "语音授权失败，本次来电请人工接听"
                    await self.pause(self.last_error)
                    return
                if self.online and self.bluetooth:
                    self.call.authorized = True
                    await self.send("ANSWER")

    async def end(self, reason):
        c = self.call
        if c:
            try:
                await c.finish(reason)
            finally:
                if self.call is c:
                    self.call = None

    async def event(self, msg):
        if msg.startswith("STATE "):
            if not re.fullmatch(r"STATE [01] [01] (0|8000|16000) [01]", msg):
                raise ValueError("线路状态无效")
            _, bt, busy, rate, sms = msg.split()
            old = self.bluetooth
            self.last_seen = time.monotonic()
            self.bluetooth, self.busy, self.rate, self.sms_ready = bt == "1", busy == "1", int(rate), sms == "1"
            if old and not self.bluetooth:
                await self.end("UNKNOWN")
                await self.pause("蓝牙已断开，请检查线路后继续")
            if self.last_seen - self.last_store > 15:
                self.last_store = self.last_seen
                await asyncio.to_thread(
                    self.store.run,
                    "REPLACE INTO voice_devices VALUES('primary',%s,1,%s,%s,%s,%s)",
                    utc(),
                    self.bluetooth,
                    self.busy,
                    self.rate,
                    self.sms_ready,
                )
            if self.call:
                await self.call.tick()
        elif msg == "RING":
            await self.ring()
        elif msg.startswith("SMS "):
            _, req, result = msg.split()
            await self.receipt(req, result)
        elif msg in ("END", "MISSED"):
            await self.end(msg)
        elif msg == "LOST" or msg.startswith("ERROR "):
            self.bluetooth = False
            if self.call:
                if self.call.active and not self.call.manual:
                    await self.send("TAKE")
                await self.end("UNKNOWN")
            await self.pause("设备断开或音频传输异常，请核实")
        elif self.call:
            await self.call.event(msg)

    async def connect(self, ws):
        provided = ws.headers.get("authorization", "").encode()
        if (
            (ws.url.scheme != "wss" and (not ws.client or ws.client.host not in ("127.0.0.1", "::1")))
            or len(self.device_key) < 32
            or not hmac.compare_digest(provided, ("Bearer " + self.device_key).encode())
            or self.socket is not None
        ):
            await ws.close(code=1008)
            return
        self.socket = ws
        self.last_seen = self.last_store = 0
        try:
            await ws.accept()
            while True:
                self.reader = asyncio.create_task(ws.receive_text())
                try:
                    msg = await asyncio.wait_for(self.reader, 8)
                finally:
                    self.reader = None
                if len(msg) > 1200 or "\n" in msg:
                    raise ValueError("设备消息无效")
                await self.event(msg)
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass
        except Exception as error:
            log.warning("voice link interrupted: %s", type(error).__name__)
        finally:
            self.last_seen = 0
            self.bluetooth = self.busy = self.sms_ready = False
            try:
                await self.end("UNKNOWN")
                await self.pause("设备离线，请复核未完成任务")
                await asyncio.to_thread(self.store.run, "UPDATE voice_devices SET connected=0")
            finally:
                self.socket = None
            try:
                await ws.close()
            except Exception:
                pass

    async def shutdown(self):
        if self.trial.ws:
            await self.trial.ws.close()
        if self.socket:
            await self.socket.close()
        for t in list(self.pending):
            t.cancel()
        await asyncio.gather(*list(self.pending), return_exceptions=True)
