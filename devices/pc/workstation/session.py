"""One transient audio session. No device identifiers, transcripts or audio are logged locally."""

import base64
import hashlib
import queue
import secrets
import threading
import time
from contextlib import redirect_stdout
from io import StringIO

from hfp_trial import Admission, Board, open_board
from . import MODELS, lab_mode
from .demo import Demo, GREETING
from .lab_link import LabLink
from .maxkb import LabError
from .link import Link


def cached(text):
    return MODELS / "prompts" / (hashlib.sha256(text.encode()).hexdigest() + ".pcm")


class SpeechOutput:
    """A single synthesizer, with generation numbers to invalidate interrupted audio."""

    def __init__(self, model):
        self.model = model
        self.jobs = queue.Queue()
        self.media = queue.Queue(maxsize=180)
        self.generation = 0
        self.failed = False
        threading.Thread(target=self.run, daemon=True).start()

    def stop(self):
        self.generation += 1
        while not self.media.empty():
            self.media.get_nowait()

    def say(self, text, rate):
        self.stop()
        data = cached(text)
        if data.is_file():
            self.enqueue(self.generation, data.read_bytes(), rate)
            self.media.put_nowait((self.generation, None))
        else:
            self.jobs.put((self.generation, text, rate))

    def enqueue(self, gen, pcm, rate):
        if rate == 8000:
            import numpy as np
            import soxr

            pcm = soxr.resample(np.frombuffer(pcm, "<i2"), 16000, 8000).tobytes()
        if gen == self.generation:
            self.media.put_nowait((gen, pcm))

    def run(self):
        while True:
            gen, text, rate = self.jobs.get()
            if gen != self.generation:
                continue
            try:
                for pcm in self.model.generate(text):
                    if gen == self.generation:
                        self.enqueue(gen, pcm, rate)
                if gen == self.generation:
                    self.media.put_nowait((gen, None))
            except Exception:
                self.failed = True

    def poll(self):
        while not self.media.empty():
            gen, chunk = self.media.get_nowait()
            if gen == self.generation:
                yield chunk


class Session:
    def __init__(self, recognizer, output, emit, stop):
        self.asr, self.output, self.emit, self.stop = recognizer, output, emit, stop
        self.rx = queue.Queue(maxsize=180)
        self.events = queue.Queue(maxsize=60)
        self.link = None
        self.tag = ""
        self.rate = 16000
        self.session = 0
        self.reset_turn()
        self.since = 0
        self.recognizing = False
        self.closed = threading.Event()
        self.error = False
        self.thread = threading.Thread(target=self.recognize, daemon=True)

    def reset_turn(self):
        self.output.stop()
        self.pending = bytearray()
        self.final = False
        self.playing = False
        self.draining = False
        self.after = "reply"

    def recognize(self):
        generation = None
        try:
            while not self.closed.is_set():
                try:
                    tag, rate, data = self.rx.get(timeout=0.15)
                except queue.Empty:
                    continue
                if tag != self.tag:
                    continue
                if generation != tag:
                    self.asr.reset(rate)
                    generation = tag
                for event, text in self.asr.feed(data):
                    self.events.put_nowait((tag, event, text))
        except Exception:
            self.error = True

    def start(self, options):
        self.thread.start()
        try:
            if options["action"] == "phone":
                self.phone(options)
            else:
                self.desktop(options)
        finally:
            self.closed.set()
            self.reset_turn()
            self.thread.join(2)
            if self.link:
                self.link.close()

    def check(self):
        if self.link:
            self.link.check()
        if self.error or self.output.failed:
            raise RuntimeError("语音处理异常")
        if self.playing and time.monotonic() - self.since > 85:
            raise TimeoutError("播报超时")

    def speak(self, text, after="reply", serial=None):
        self.reset_turn()
        self.session += 1
        self.serial = serial or str(self.session)
        self.playing = True
        self.since = time.monotonic()
        self.after = after
        self.output.say(text, self.rate)
        self.emit("assistant", text)

    def heard(self, interrupt):
        while not self.events.empty():
            tag, event, text = self.events.get_nowait()
            if tag != self.tag:
                continue
            if event == "begin":
                self.recognizing = True
                interrupt()
                self.reset_turn()
                self.emit("partial", "正在听…")
                if self.link:
                    self.link.send(tag, "BEGIN")
            elif event == "partial":
                self.emit("partial", text)
            elif event == "final":
                self.recognizing = False
                self.emit("user", text or "（没有听清）")
                if self.link:
                    self.link.send(tag, "FINAL " + text[:500])
                else:
                    self.speak(*self.demo.answer(text))

    def receive_output(self):
        for data in self.output.poll():
            if data is None:
                self.final = True
            else:
                self.pending.extend(data)

    def desktop(self, opts):
        import sounddevice as sd

        self.demo = Demo()
        mic = opts["action"] == "mic"
        self.tag = secrets.token_hex(8)

        def callback(raw, frames, clock, status):
            try:
                self.rx.put_nowait((self.tag, 16000, bytes(raw)))
            except queue.Full:
                self.error = True

        output = sd.RawOutputStream(samplerate=16000, channels=1, dtype="int16", latency="low", blocksize=320)
        source = None
        try:
            output.start()
            if mic:
                source = sd.RawInputStream(
                    samplerate=16000, channels=1, dtype="int16", blocksize=512, callback=callback
                )
                source.start()
                self.emit("status", "麦克风演练中，请使用耳机避免回声。")
                self.speak(GREETING)
            else:
                self.speak(opts["text"][:160])

            def interrupt():
                output.abort()
                output.start()

            while not self.stop.is_set():
                self.check()
                self.heard(interrupt)
                self.receive_output()
                if self.pending:
                    chunk = bytes(self.pending[:640])
                    del self.pending[:640]
                    output.write(chunk)
                elif self.final:
                    self.playing = self.final = False
                    if not mic or self.after in ("take", "close"):
                        output.stop()
                        return
                else:
                    self.stop.wait(0.006)
        finally:
            if source:
                source.close()
            output.close()

    def phone(self, options):
        caller = options["caller"]
        gate = Admission(caller, window=1800)
        if lab_mode():
            if not options.get("online"):
                raise LabError("试用包必须勾选连接后台并通过 MaxKB 验证，AI 电话未开启。")
            self.emit("status", "正在核对 MaxKB、可用内存和已发布知识…")
            self.link = LabLink()
        if self.stop.is_set():
            return
        with open_board() as port:
            board = Board(port)
            self.emit("status", "正在核对 ESP32 和蓝牙免提，请保持手机空闲。")
            with redirect_stdout(StringIO()):
                if not board.select("probe", cancelled=self.stop.is_set):
                    raise TimeoutError("蓝牙未就绪")
            if self.stop.is_set():
                return
            if options.get("online") and not self.link:
                self.emit("status", "正在核对后台授权、知识库与录音条件。")
                self.link = Link()
            gate.begun = time.monotonic()
            deadline = gate.begun + 1800
            while not self.stop.is_set() and time.monotonic() < deadline:
                self.check()
                if self.link and self.link.paused:
                    raise LabError(self.link.reason)
                self.emit("armed", "等待指定测试来电。停止或休眠后须重新开启。")
                self.tag = secrets.token_hex(8)
                if not self.link:
                    self.demo = Demo()
                self.recognizing = False
                try:
                    self.listen(board, gate, deadline)
                finally:
                    self.reset_turn()
                    if gate.accepted and not gate.ended and not gate.manual:
                        board.send("STOP")
                        board.send("TAKE")
                if gate.manual or not gate.ended or self.stop.is_set():
                    break
                if deadline <= time.monotonic():
                    return
                gate = Admission(caller, window=deadline - time.monotonic())
                gate.await_idle = True

    def listen(self, board, gate, deadline):
        accepted = last = received = sent = 0
        active = False
        releasing = False
        self.rate = 0
        previous = time.monotonic()

        def command(text):
            allowed = gate.command(text)
            if not allowed:
                raise RuntimeError("接听条件已变化")
            board.send(allowed)

        def answer():
            nonlocal accepted
            if self.stop.is_set() or time.monotonic() >= deadline:
                raise InterruptedError()
            if isinstance(self.link, LabLink):
                self.link.allow_answer()
            command("ANSWER")
            accepted = time.monotonic()

        while not self.stop.is_set() and time.monotonic() < deadline:
            self.check()
            if self.link and self.link.paused and not releasing:
                if not gate.active:
                    raise LabError(self.link.reason)
                releasing = True
                self.reset_turn()
                self.recognizing = False
                command("STOP")
                self.emit("status", self.link.reason + " 正在转人工。")
            now = time.monotonic()
            if now - previous > 4:
                raise TimeoutError("线路暂停")
            previous = now
            for raw in board.events():
                for item in gate.observe(raw):
                    if item == "RING":
                        if self.link:
                            self.link.send(self.tag, "RING " + gate.expected)
                        else:
                            answer()
                    elif item == "ACTIVE":
                        last = now
                        # Some phones negotiate SCO for ringing before sending ACTIVE.
                        state = getattr(board, "state", None)
                        if not self.rate and state and state[2] in (8000, 16000):
                            gate.rate = self.rate = state[2]
                            if self.link:
                                self.link.send(self.tag, "RATE " + str(self.rate))
                        self.emit("status", "测试电话已接听，等待双向音频。")
                    elif item.startswith("RATE "):
                        rate = int(item[5:])
                        if self.rate and rate != self.rate:
                            raise RuntimeError("音频格式变化")
                        self.rate = rate
                    elif item.startswith("PCM "):
                        data = base64.b64decode(item[4:], validate=True)
                        if not data or len(data) % 4 or not self.rate:
                            raise RuntimeError("音频帧无效")
                        received += len(data) // 2
                        last = now
                        if not active:
                            active = True
                            self.emit("status", f"通话中 · {self.rate} Hz · 可随时接手")
                            if not self.link:
                                self.speak(GREETING)
                        if not releasing:
                            self.rx.put_nowait((self.tag, self.rate, data[: len(data) // 2]))
                    elif item.startswith("DONE ") and self.draining and item[5:] == self.serial:
                        self.playing = self.draining = False
                        if self.after == "take":
                            command("TAKE")
                            return
                        if self.after == "close":
                            command("HANG")
                    if self.link and not item.startswith(("NUMBER ", "STATE ")) and item not in ("RING", "LOST"):
                        self.link.send(self.tag, item)
                if gate.finished or gate.manual:
                    self.emit("status", gate.reason)
                    return
            if gate.matched and not accepted and gate.ring is not None and now - gate.ring > 8:
                raise TimeoutError("后台尚未确认本次来电")
            if accepted and not gate.active and now - accepted > 10:
                raise TimeoutError("手机未确认接听")
            if gate.active and now - last > 4:
                raise TimeoutError("音频中断")
            if self.link and self.link.paused and not releasing:
                continue
            if not releasing:
                self.heard(lambda: command("STOP"))
            while self.link and not self.link.inbox.empty():
                tag, _, text = self.link.inbox.get_nowait().partition(" ")
                if tag != self.tag or self.stop.is_set():
                    continue
                if text == "ANSWER":
                    answer()
                elif text == "STOP":
                    self.reset_turn()
                    command("STOP")
                elif text.startswith("SAY ") and not self.recognizing and gate.active and self.rate:
                    _, serial, speech = text.split(" ", 2)
                    if not serial.isdigit() or not 1 <= len(serial) <= 9:
                        raise ValueError("播报编号无效")
                    self.speak(speech, serial=serial)
                elif text in {"TAKE", "HANG"}:
                    command(text)
                    if text == "TAKE":
                        return
            if not active:
                continue
            self.receive_output()
            # At most 60 ms ahead of the actual SCO receive clock, even after a long silence.
            sent = max(received, sent)
            if self.pending and sent - received < self.rate * 0.12:
                frame = bytes(self.pending[: self.rate // 25])
                del self.pending[: len(frame)]
                command("PLAY " + base64.b64encode(frame).decode("ascii"))
                sent += len(frame)
            if not self.pending and self.final:
                self.final = False
                command("DRAIN " + self.serial)
                self.draining = True
