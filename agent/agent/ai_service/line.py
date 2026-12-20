"""One physical HFP call. The phone handles manual takeover locally, even if the network fails."""

import asyncio
import base64
import time

from .dialogue import Dialog, Reply, private_text
from .media import Tape, MAX_MEDIA
from .policy import NOTICE, bill, phone_number, utc, PHONE
from .store import encode, uid


class Call:
    def __init__(self, service, cid, phone, outbound, cfg, book, item=None):
        self.s = service
        self.local_audio = getattr(service, "local_audio", False) is True
        self.id, self.phone, self.outbound, self.item = cid, phone, outbound, item
        self.cfg, self.book = cfg, book
        self.lab = getattr(service, "lab", None) if self.local_audio else None
        self.dialog = Dialog(book, service.gateway, service.track, cid, lab=self.lab)
        self.active = self.manual = self.waiting = self.notified = self.refused = self.privacy = self.done = False
        self.tape = self.reader = self.turn = self.timer = None
        self.frames = asyncio.Queue(maxsize=1300)
        self.transcript = []
        self.serial = 0
        self.rate = 0
        self.created = self.last = time.monotonic()
        self.ending = self.truncated = False
        self.authorized = outbound
        self.spoken = asyncio.Event()
        self.tasks = set()

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)

        def completed(task):
            self.tasks.discard(task)
            if not task.cancelled() and task.exception() and not self.done and not self.manual:
                if not self.waiting:
                    self.spawn(self.handoff("对话处理异常"))
                else:
                    self.s.last_error = "人工接管流程异常，请立即核实线路"

        t.add_done_callback(completed)
        return t

    def update(self, text, role):
        if not self.privacy:
            self.transcript.append({"at": utc().isoformat(), "speaker": role, "text": private_text(text)[:500]})

    async def sql(self, sql, *args):
        return await asyncio.to_thread(self.s.store.run, sql, *args)

    def start_audio(self):
        if not self.active or not self.rate or self.manual or self.reader or self.done or self.tape or self.privacy:
            return
        self.tape = Tape(self.rate)
        if not self.local_audio:
            self.reader = self.spawn(self.listen())
        self.turn = self.spawn(
            self.say(Reply(NOTICE + (self.book.arrival if self.outbound else self.book.greeting), "notice"))
        )

    async def listen(self):
        try:
            await self.s.speech.transcribe(self.rate, self.frames, self.heard)
        except Exception:
            if not self.manual and not self.done:
                await self.handoff("语音识别中断")

    def pcm(self, encoded):
        if self.manual or self.done or not self.tape or self.privacy:
            return
        raw = base64.b64decode(encoded, validate=True)
        if not raw or len(raw) % 4 or len(raw) > 640:
            raise ValueError("音频帧无效")
        rx = raw[: len(raw) // 2]
        if self.truncated:
            return
        if len(self.tape.buf) + len(raw) > MAX_MEDIA - 64:
            self.truncated = True
            self.spawn(self.handoff("录音达到单段上限，需人工接手"))
            return
        self.tape.append(rx, raw[len(rx) :])
        if self.reader and not self.reader.done():
            self.frames.put_nowait(rx)

    async def interrupt(self):
        self.serial += 1
        if self.turn and not self.turn.done() and self.turn is not asyncio.current_task():
            self.turn.cancel()
        await self.s.send("STOP")

    async def heard(self, event, text):
        self.last = time.monotonic()
        if self.done or self.manual or self.ending:
            return
        if self.waiting:
            if event == "SentenceEnd" and "录" in text and any(w in text for w in ("不", "别", "停", "拒绝")):
                self.privacy = True
            return
        if event == "SentenceBegin":
            await self.interrupt()
            return
        await self.interrupt()
        self.update(text, "客户")
        self.turn = self.spawn(self.answer(text))

    async def answer(self, text):
        turn = self.serial
        result = await self.dialog.answer(text)
        if (
            self.lab
            and result.action != "privacy"
            and (self.lab.reason or self.done or self.manual or self.s.call is not self or self.serial != turn)
        ):
            # Do not trust upstream cancellation alone. A new turn may already own the line.
            return
        if result.code:

            def link():
                with self.s.store.tx() as tx:
                    tx.links(self.id, [bill(result.code)])

            await asyncio.to_thread(link)
        if result.action == "privacy":
            self.privacy = True
            self.transcript.clear()
            self.tape = None
            await self.sql("UPDATE voice_calls SET media_state='REFUSED' WHERE id=%s", self.id)
        if result.action in ("privacy", "handoff"):
            await self.handoff(result.text)
        else:
            if result.action == "refused":
                self.refused = True
                if not self.local_audio and PHONE.fullmatch(self.phone):
                    await self.sql(
                        "INSERT IGNORE INTO voice_blocklist VALUES (%s,'客户拒收或错号',%s)", self.phone, utc()
                    )
            await self.say(result)

    async def say(self, result):
        if self.manual or self.done:
            return
        self.serial += 1
        serial = self.serial
        self.spoken.clear()
        try:
            if self.local_audio:
                await self.s.send(f"SAY {serial} {result.text.replace(chr(10), ' ').replace(chr(13), ' ')}")
                await asyncio.wait_for(self.spoken.wait(), 90)
            else:
                size = self.rate // 25
                offset = 0
                start = None
                async for buf in self.s.speech.synthesize(result.text, self.rate):
                    if not size or len(buf) % 2:
                        raise ValueError("合成帧错误")
                    if start is None:
                        start = time.monotonic()
                    for p in range(0, len(buf), size):
                        if serial != self.serial or self.manual or self.done:
                            return
                        frame = buf[p : p + size]
                        await self.s.send("PLAY " + base64.b64encode(frame).decode())
                        offset += len(frame)
                        deadline = start + offset / (2 * self.rate)
                        await asyncio.sleep(max(0, deadline - time.monotonic() - 0.10))
                        if time.monotonic() - deadline > 0.04:
                            start = time.monotonic() - offset / (2 * self.rate)
                if not offset:
                    raise ValueError("未收到合成音频")
                await self.s.send("DRAIN " + str(serial))
                await asyncio.wait_for(self.spoken.wait(), 5)
            if self.manual or self.done or self.serial != serial:
                return
            self.update(result.text, "客服")
            self.last = time.monotonic()
            if result.action == "notice":
                self.notified = self.outbound
            if result.action in ("close", "refused", "timeout"):
                self.ending = True
                await self.s.send("HANG")
        except Exception:
            if not self.waiting:
                await self.handoff("播报未完成")
            elif result.action == "timeout" and not self.manual and not self.done:
                self.ending = True
                self.last = time.monotonic()
                await self.s.send("HANG")

    async def handoff(self, reason):
        if self.manual or self.done or self.waiting:
            return
        self.waiting = True
        await self.interrupt()
        self.timer = self.spawn(self.timeout())

        def register():
            with self.s.store.tx() as tx:
                tx.task(self.id, reason, "WAITING")

        await asyncio.to_thread(register)
        if self.manual or self.done:
            return
        self.s.background(self.s.alert(self, reason))
        if self.rate and not self.manual and not self.done:
            self.turn = self.spawn(self.say(Reply(self.book.waiting)))

    async def timeout(self):
        await asyncio.sleep(self.cfg.wait_seconds)
        if self.manual or self.done:
            return
        await self.interrupt()
        await self.sql("UPDATE voice_followups SET state='TODO' WHERE call_id=%s AND state='WAITING'", self.id)
        if self.manual or self.done:
            return
        self.s.background(self.s.alert(self, "无人接手，请安排回电", callback=True))
        if self.rate:
            self.turn = self.spawn(self.say(Reply("暂时未能接通工作人员，稍后我们会安排回电。再见。", "timeout")))
        else:
            self.ending = True
            self.last = time.monotonic()
            await self.s.send("HANG")

    async def take(self):
        if self.manual:
            return
        self.manual = True
        self.stop_tasks()
        await self.sql("UPDATE voice_calls SET handover=%s,state='MANUAL' WHERE id=%s", utc(), self.id)
        await self.sql(
            "UPDATE voice_followups SET state='TAKEN' WHERE call_id=%s AND state IN ('WAITING','TODO')", self.id
        )

    def stop_tasks(self):
        for task in list(self.tasks):
            if task is not asyncio.current_task():
                task.cancel()

    async def finish(self, reason):
        if self.done:
            return
        self.done = True
        self.stop_tasks()
        if self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)
        state = reason
        if reason == "END":
            if self.refused:
                state = "REFUSED"
            elif self.manual:
                state = "MANUAL"
            elif self.waiting or (self.active and self.outbound and not self.notified):
                state = "CALLBACK"
            elif self.notified:
                state = "NOTIFIED"
            else:
                state = "COMPLETED" if self.active else "MISSED"
        media = "REFUSED" if self.privacy else "NONE"
        if not self.privacy and self.tape and self.tape.buf:
            try:
                await asyncio.to_thread(self.s.vault.put, self.s.store, self.id, self.tape.wav(), self.cfg.retain_days)
                media = "PARTIAL" if self.manual or self.truncated or reason == "UNKNOWN" else "SAVED"
            except Exception:
                media = "ERROR"
        elif self.active and not self.privacy:
            media = "ERROR"

        def persist():
            with self.s.store.tx() as tx:
                tx.run(
                    "UPDATE voice_calls SET state=%s,ended=%s,notified=%s,media_state=%s,transcript=%s WHERE id=%s",
                    state,
                    utc(),
                    int(self.notified and not self.refused),
                    media,
                    encode([] if self.privacy else self.transcript),
                    self.id,
                )
                if self.item:
                    tx.run("UPDATE voice_items SET state=%s WHERE id=%s", state, self.item)
                if state == "UNKNOWN" and self.lab and self.manual:
                    # Preserve the confirmed handover. An interrupted socket isn't a second callback request.
                    tx.audit("device", "manual_end_unknown", self.id)
                elif state == "UNKNOWN":
                    tx.task(self.id, "交还未确认，请核实手机" if self.lab else "通话结果不明，请核实")
                elif state == "MISSED":
                    tx.task(
                        self.id, "电话未接，请人工决定是否重拨或发短信" if self.outbound else "未接来电，请安排回电"
                    )
                elif state == "CALLBACK" and not self.waiting:
                    tx.task(self.id, "已接通，但到货通知未播完，请人工跟进")
                elif self.waiting:
                    tx.run("UPDATE voice_followups SET state='TODO' WHERE call_id=%s AND state='WAITING'", self.id)
                if media == "ERROR":
                    tx.audit("device", "media_failed", self.id)

        await asyncio.to_thread(persist)
        if reason == "UNKNOWN":
            await self.s.pause("线路中断，结果待核对")
        if (
            self.outbound
            and self.notified
            and not self.refused
            and not self.privacy
            and reason == "END"
            and self.cfg.sms
        ):
            try:
                await self.s.sms(self.id, "device", uid(), manual=False)
            except Exception:
                await self.s.follow(self.id, "地址短信未确认，请核实发送结果")

    async def event(self, msg):
        event, _, arg = msg.partition(" ")
        if event == "NUMBER":
            number = phone_number(arg)
            if PHONE.fullmatch(number) and not self.outbound:
                self.phone = number
                await self.sql("UPDATE voice_calls SET phone=%s WHERE id=%s", number, self.id)
        elif event == "ACTIVE" and not self.active:
            if not self.authorized:
                await self.s.send("TAKE")
                await self.take()
                return
            self.active = True
            self.last = time.monotonic()
            await self.sql("UPDATE voice_calls SET state='ACTIVE',answered=%s WHERE id=%s", utc(), self.id)
            self.start_audio()
        elif event == "RATE" and arg in ("8000", "16000"):
            if self.tape and self.rate != int(arg):
                raise ValueError("通话采样率改变")
            self.rate = int(arg)
            self.start_audio()
        elif event == "PCM":
            self.pcm(arg)
        elif event == "DONE" and arg == str(self.serial):
            self.spoken.set()
        elif event in ("TAKEN", "MANUAL"):
            await self.take()

    async def tick(self):
        if self.done or self.manual:
            return
        age = time.monotonic() - self.last
        if self.ending and age > 8:
            await self.s.send("TAKE")
            await self.s.end("UNKNOWN")
            return
        if self.waiting or self.ending:
            return
        if not self.active and time.monotonic() - self.created > 55:
            if self.outbound:
                await self.s.send("HANG")
            await self.s.end("UNKNOWN")
        elif self.active and age > 5 and not self.rate:
            await self.handoff("蓝牙通话音频未建立")
        elif self.active and age > 13 and (not self.turn or self.turn.done()):
            self.last = time.monotonic()
            self.turn = self.spawn(self.answer(""))
