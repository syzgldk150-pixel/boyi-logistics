"""An inbound-only, opt-in test line. Never shares a socket or a command queue with Android."""

import asyncio
import hashlib
import hmac
import ipaddress
import re
import secrets
import time
from datetime import timedelta

from fastapi import WebSocketDisconnect

from .lab import Lab
from .line import Call
from .policy import PHONE, utc
from .store import uid


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def private_peer(ws):
    try:
        addr = ipaddress.ip_address(ws.client.host)
        return addr.is_loopback or (ws.url.scheme == "wss" and addr in ipaddress.ip_network("100.64.0.0/10"))
    except (ValueError, AttributeError):
        return False


class Workstation:
    local_audio = True

    def __init__(self, service, allowed):
        self.service, self.allowed = service, allowed
        self.store = service.store
        self.gateway, self.track, self.vault = service.gateway, service.track, service.vault
        self.background, self.alert = service.background, service.alert
        self.lock = asyncio.Lock()
        self.reader = None
        self.ws = self.call = None
        self.last = 0
        self.last_error = ""
        self.lab = None
        self.lab_error = ""

    def lab_status(self):
        if self.lab and self.online:
            return self.lab.status()
        return dict(
            state="paused" if self.lab_error else "offline",
            reason=self.lab_error,
            version="",
            preview=False,
        )

    @property
    def online(self):
        return bool(self.ws and time.monotonic() - self.last < 7)

    def device(self):
        with self.store.tx() as tx:
            row = tx.one("SELECT paired FROM voice_workstation WHERE id=1")
        return dict(paired=row["paired"], online=self.online, busy=bool(self.call))

    def edit(self, op, actor):
        with self.store.tx() as tx:
            row = tx.one("SELECT * FROM voice_workstation WHERE id=1 FOR UPDATE")
            if op == "pair":
                if row["paired"]:
                    raise ValueError("请先撤销原工作站授权")
                code = secrets.token_hex(8).upper()
                tx.run(
                    "UPDATE voice_workstation SET issuer=%s,pair_digest=%s,expires=%s WHERE id=1",
                    actor,
                    digest(code),
                    utc() + timedelta(minutes=5),
                )
                result = {"code": code}
            elif op == "revoke":
                tx.run(
                    "UPDATE voice_workstation SET issuer=NULL,pair_digest=NULL,expires=NULL,device_digest=NULL,paired=NULL WHERE id=1"
                )
                result = {"revoked": True}
            else:
                raise ValueError("操作无效")
            tx.audit(actor, op, "workstation")
            return result

    def authenticate(self, command, value):
        if not self.allowed:
            raise ValueError("工作站未启用")
        with self.store.tx() as tx:
            row = tx.one("SELECT * FROM voice_workstation WHERE id=1 FOR UPDATE")
            pairing = command == "PAIR"
            expected = row["pair_digest" if pairing else "device_digest"]
            if not expected or not hmac.compare_digest(expected, digest(value)) or not self.allowed(row["issuer"]):
                raise ValueError("工作站未授权")
            if pairing:
                if not row["expires"] or utc() >= row["expires"]:
                    raise ValueError("配对已过期")
                key = secrets.token_hex(32)
                tx.run(
                    "UPDATE voice_workstation SET device_digest=%s,paired=%s,pair_digest=NULL,expires=NULL WHERE id=1",
                    digest(key),
                    utc(),
                )
                tx.audit(row["issuer"], "paired", "workstation")
                return key
            return row["issuer"]

    def readiness(self):
        cfg, book, _, published = self.store.config()
        if (
            not published
            or not self.vault.ready
            or not cfg.notify_id
            or not self.service.console_url.startswith("https://")
            or self.service.hold()
        ):
            raise ValueError("须先发布知识并配置录音和人工提醒")
        return cfg, book, published

    async def send(self, text):
        if not self.online or not self.call:
            raise ValueError("工作站离线")
        if text.split(" ", 1)[0] not in {"SAY", "ANSWER", "STOP", "TAKE", "HANG"}:
            raise ValueError("不支持的工作站操作")
        await asyncio.wait_for(self.ws.send_text(self.tag + " " + text), 2)

    async def pause(self, reason):
        self.last_error = reason

    async def end(self, reason):
        if self.call:
            try:
                await self.call.finish(reason)
            finally:
                self.call = None

    async def event(self, message):
        if message == "PING":
            self.last = time.monotonic()
            await asyncio.wait_for(self.ws.send_text("PONG"), 2)
            if self.call:
                await self.call.tick()
            return
        if self.lab:
            if message.startswith(("KBREADY ", "HITS ")) or message == "KBDOWN":
                await self.lab.event(message)
                return
            if self.lab.preview:
                raise ValueError("试问连接禁止控制电话")
        tag, _, text = message.partition(" ")
        kind, _, arg = text.partition(" ")
        if not re.fullmatch("[0-9a-f]{16}", tag):
            raise ValueError("通话标识无效")
        if kind == "RING" and not self.call and PHONE.fullmatch(arg):
            if self.lab and not self.lab.ready:
                await self.lab.pause("MaxKB 未就绪，AI 电话已暂停")
                return
            cfg, book, version = await asyncio.to_thread(self.readiness)
            if self.lab and (not self.lab.ready or version != self.lab.version):
                await self.lab.pause("请同步最新已发布知识")
                return
            cid = uid()
            await asyncio.to_thread(
                self.store.run,
                """INSERT INTO voice_calls(id,direction,phone,state,started,version_id,transcript)
                    VALUES(%s,'TRIAL',%s,'RINGING',%s,%s,'[]')""",
                cid,
                arg,
                utc(),
                version,
            )
            self.tag = tag
            self.call = Call(self, cid, arg, False, cfg, book)
            self.call.authorized = True
            if self.lab:
                await self.lab.verify()
            await self.send("ANSWER")
        elif not self.call or self.tag != tag:
            return
        elif text in {"END", "MISSED"}:
            await self.end(text)
        elif kind in {"BEGIN", "FINAL"} and self.call.active and self.call.rate:
            await self.call.heard("SentenceBegin" if kind == "BEGIN" else "SentenceEnd", arg[:500])
        elif kind in {"RATE", "ACTIVE", "PCM", "DONE", "TAKEN", "MANUAL"}:
            await self.call.event(text)
        else:
            raise ValueError("工作站事件无效")

    async def connect(self, ws):
        if not private_peer(ws) or not self.allowed:
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            auth = await asyncio.wait_for(ws.receive_text(), 5)
            if not re.fullmatch(r"(PAIR [A-F0-9]{16}|(?:JOIN|LAB|LABTEST) [a-f0-9]{64})", auth):
                return
            command, value = auth.split()
            async with self.lock:
                if self.ws:
                    return
                result = await asyncio.to_thread(self.authenticate, command, value)
                if command == "PAIR":
                    await ws.send_text("BOUND " + result)
                    return
                if command == "LABTEST":
                    if self.service.hold():
                        raise ValueError("服务正在切换")
                    _, book, _, version = await asyncio.to_thread(self.store.config)
                else:
                    _, book, version = await asyncio.to_thread(self.readiness)
                if command in {"LAB", "LABTEST"}:
                    try:
                        self.lab = Lab(self, result, book, version, preview=command == "LABTEST")
                    except ValueError:
                        self.lab_error = "无法生成公开问句清单，请检查发布版本及问句内容"
                        raise
                self.lab_error = ""
                self.ws = ws
                self.last = started = checked = time.monotonic()
            await ws.send_text("READY")
            if self.lab:
                await asyncio.wait_for(ws.send_text(self.lab.manifest()), 3)
            while self.ws is ws and self.online and time.monotonic() - started < 1810:
                self.reader = asyncio.create_task(ws.receive_text())
                try:
                    frame = await asyncio.wait_for(self.reader, 7)
                finally:
                    self.reader = None
                if len(frame) > 1200 or "\n" in frame or "\r" in frame:
                    break
                if time.monotonic() - checked > 5 or " RING " in frame:
                    await asyncio.to_thread(self.authenticate, "JOIN", value)
                    checked = time.monotonic()
                await self.event(frame)
        except (WebSocketDisconnect, TimeoutError, asyncio.TimeoutError, ValueError):
            pass
        except Exception:
            self.last_error = "工作站通信失败，请检查配置和连接"
        finally:
            if self.ws is ws:
                self.last = 0
                if self.lab:
                    self.lab.stop("本地知识库已断开")
                    self.lab = None
                try:
                    await self.end("UNKNOWN")
                finally:
                    self.ws = None
            try:
                await ws.close()
            except Exception:
                pass
