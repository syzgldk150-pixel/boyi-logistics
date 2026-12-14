"""A USB host for one authorized HFP test call. Never dials or sends SMS."""

from __future__ import annotations

import argparse
import base64
import getpass
import re
import time
from pathlib import Path
from urllib.parse import urlsplit


WAIT_SECONDS = 100


class AudioFault(RuntimeError):
    """Only fixed diagnostic messages may be shown in the test window."""


BOARD_ERRORS = {
    "AUDIO": "开发板音频异常，固件未区分原因。",
    "UART_FRAME": "USB 串口帧损坏。",
    "USB_QUEUE": "开发板回传队列已满。",
    "RX_SIZE": "蓝牙接收帧长度异常。",
    "CALLBACK": "蓝牙音频回调注册失败。",
    "PLAY_FRAME": "开发板无法解码播报帧。",
    "PLAY_FULL": "播报缓冲区已满，蓝牙未及时取走声音。",
    "ROUTE": "手机音频切换失败。",
    "BUSY": "线路占用，请在手机上确认状态。",
    "ANSWER": "蓝牙接听指令失败。",
    "HANG": "蓝牙挂机指令失败。",
}


class Board:
    def __init__(self, port):
        self.port = port
        self.buf = bytearray()
        self.last_ping = 0
        self.last_status = time.monotonic()
        self.profile = None
        self.state = None
        self.bonds = 0
        self.window = False

    def send(self, text):
        if not re.fullmatch(
            r"(?:PING|INFO|TEST|TESTPAIR|MAIN|TESTANSWER|TAKE|HANG|STOP|DRAIN [0-9]{1,9}|(?:PLAY|LOOP) [A-Za-z0-9+/=]{1,860})",
            text,
        ):
            raise ValueError("不支持的测试指令")
        msg = ("@" + text + "\n").encode("ascii")
        if self.port.write(msg) != len(msg):
            raise OSError("USB 指令未完整发送")

    def events(self):
        now = time.monotonic()
        if now - self.last_status > 6:
            raise TimeoutError("无开发板心跳")
        if now - self.last_ping >= 1:
            self.send("PING")
            self.last_ping = now
        self.buf.extend(self.port.read(max(1, self.port.in_waiting)))
        while b"\n" in self.buf:
            raw, _, self.buf = self.buf.partition(b"\n")
            if not raw.startswith(b"@") or len(raw) > 1024:
                continue
            message = raw[1:].decode("ascii").strip()
            if re.fullmatch(r"STATE [01] [01] (?:0|8000|16000)", message):
                self.state = tuple(int(v) for v in message.split()[1:])
                self.last_status = now
            if re.fullmatch(r"PROFILE (MAIN|TEST) [012] [01]", message):
                _, self.profile, n, w = message.split()
                self.bonds, self.window = int(n), w == "1"
            if message.startswith("ERROR "):
                raise AudioFault(BOARD_ERRORS.get(message[6:], "开发板拒绝操作，请检查连接。"))
            yield message
        if len(self.buf) > 1024:
            raise ValueError("串口数据无效")

    def select(self, mode, *, cancelled=lambda: False):
        self.send("INFO")
        start = time.monotonic()
        seen = False
        requested = False
        confirmations = 0
        while time.monotonic() - start < 85 and not cancelled():
            for event in self.events():
                if not self.profile or self.state is None:
                    continue
                if not seen:
                    seen = True
                    if mode == "status":
                        print("线路", self.profile, "绑定数", self.bonds, "连接/占线/采样率", self.state, flush=True)
                        return True
                    if self.state[1] or self.state[2] or (mode != "main" and self.profile == "MAIN" and self.state[0]):
                        raise RuntimeError("请先结束通话并关闭原工作手机的蓝牙")
                    self.send({"main": "MAIN", "pair": "TESTPAIR"}.get(mode, "TEST"))
                    requested = True
                    continue
                if requested:
                    if not event.startswith("PROFILE "):
                        continue
                    requested = False
                    if mode == "main":
                        print("已切回工作线路，可打开原工作手机的蓝牙。")
                        return self.profile == "MAIN"
                    if self.profile != "TEST":
                        raise RuntimeError("未进入临时线路")
                    if self.window:
                        print("请在 60 秒内从 iPhone 蓝牙设置中点选 Boyi Voice。", flush=True)
                    elif self.bonds != 2:
                        raise RuntimeError("请先执行 pair 配对")
                    else:
                        print("正在连接已配对的测试手机。", flush=True)
                if event.startswith("STATE "):
                    confirmations = confirmations + 1 if self.state == (1, 0, 0) else 0
                    if confirmations >= 3:
                        print("测试手机蓝牙免提已连接，线路空闲。", flush=True)
                        return True
        return False


def open_board():
    import serial
    from serial.tools import list_ports

    ports = [p.device for p in list_ports.comports() if p.vid == 0x10C4 and p.pid == 0xEA60]
    if len(ports) != 1:
        raise RuntimeError("需要连接唯一的 CP210x 开发板")
    port = serial.Serial(port=None, baudrate=1500000, timeout=0.005, write_timeout=0.4)
    port.dtr = False
    port.rts = False
    port.port = ports[0]
    port.open()
    time.sleep(1.5)
    port.reset_input_buffer()
    return port


def mobile(value):
    value = re.sub(r"[ ()-]", "", value)
    value = re.sub(r"^(?:[+]86|0086|86)(?=1[3-9][0-9]{9}$)", "", value)
    if not re.fullmatch("1[3-9][0-9]{9}", value):
        return ""
    return value


class Admission:
    """No unrelated caller identifiers or sound may leave the local computer."""

    def __init__(self, caller, *, window=WAIT_SECONDS):
        self.window = window
        self.expected = mobile(caller)
        if not self.expected:
            raise ValueError("请输入授权测试手机号")
        self.matched = False
        self.ignored = False
        self.await_idle = False
        self.rate = 0
        self.ring = self.number = None
        self.accepted = False
        self.active = False
        self.finished = False
        self.manual = False
        self.reason = ""
        self.ended = False
        self.begun = time.monotonic()

    def observe(self, event):
        now = time.monotonic()
        if self.finished:
            return []
        if not self.matched and now - self.begun >= self.window:
            self.finished = True
            self.reason = "等待超时，未接听来电。"
            return []
        if event.startswith("STATE 0 "):
            event = "LOST"
        # An unrelated call cannot consume this slot. Require both its end
        # and a fresh idle heartbeat before accepting any new evidence.
        if not self.matched and event in {"MISSED", "END"}:
            self.ring = self.number = None
            self.await_idle = True
            self.ignored = False
            self.reason = "该来电已结束，等待线路空闲。"
            return []
        if event in {"END", "MISSED", "LOST"}:
            self.finished = True
            self.ended = event == "END"
            self.reason = {"END": "通话已结束。", "MISSED": "来电已结束，未接通。", "LOST": "蓝牙断开。"}[event]
            return [event] if self.matched else []
        if event in {"TAKEN", "MANUAL"}:
            self.manual = True
            self.reason = "手机已接管，请在手机上确认通话状态。"
            self.finished = not self.matched
            return [event] if self.matched else []
        if self.manual:
            return [event + " 0"] if event.startswith("STATE ") else []
        if self.await_idle:
            if event == "STATE 1 0 0":
                self.await_idle = False
                self.reason = "已恢复空闲，继续等指定号码。"
            return [event + " 0"] if event.startswith("STATE ") else []
        if event.startswith("STATE "):
            # iPhone may already have opened SCO for the ringtone, before
            # answer. Some gateways don't repeat RATE when the call begins.
            rate = int(event.split()[-1])
            if self.active and rate in (8000, 16000) and self.rate != rate:
                self.rate = rate
                return [event + " 0", f"RATE {rate}"]
            return [event + " 0"]
        if self.ignored:
            return []
        if event == "RING" and not self.matched:
            self.ring = now
            self.reason = "收到响铃，正在本机核对来电号码。"
        if event == "NUMBER" or event.startswith("NUMBER "):
            number = mobile(event[7:])
            if number != self.expected:
                self.ring = self.number = None
                self.finished = self.matched
                self.ignored = True
                self.reason = "号码不一致，跳过本次来电。" if number else "来电号码不完整，跳过本次来电。"
                return []
            self.number = now
            if self.ring is None:
                self.reason = "号码符合，等待蓝牙来电信号。"
        if not self.matched:
            if self.ring is not None and self.number is not None and abs(self.ring - self.number) < 6:
                self.matched = True
                self.reason = ""
                return ["RING", "NUMBER " + self.expected]
            return []
        if event == "ACTIVE" and self.accepted:
            self.active = True
            return [event]
        if self.accepted and event in ("RATE 8000", "RATE 16000"):
            self.rate = int(event[5:])
            return [event]
        if self.active and re.fullmatch(r"(?:PCM [A-Za-z0-9+/=]{1,856}|DONE [0-9]{1,9})", event):
            return [event]
        return []

    def command(self, msg):
        if self.finished or self.manual:
            return None
        if msg == "CHECK":
            return "PING"
        if msg == "ANSWER" and self.matched and not self.accepted and time.monotonic() - self.ring < 10:
            self.accepted = True
            return "TESTANSWER"
        if self.active and re.fullmatch(r"(?:TAKE|STOP|HANG|DRAIN [0-9]{1,9}|PLAY [A-Za-z0-9+/=]{1,860})", msg):
            return msg
        return None


def bridge(board, gate, url, token):
    from websockets.sync.client import connect

    dest = urlsplit(url)
    if (
        dest.scheme != "wss"
        or not dest.hostname
        or dest.username
        or dest.password
        or dest.query
        or dest.fragment
        or dest.path != "/voice/v1/device"
        or len(token) < 32
    ):
        raise ValueError("请使用完整的 WSS 设备地址和设备凭据")
    with connect(
        url,
        additional_headers={"Authorization": "Bearer " + token},
        open_timeout=5,
        close_timeout=2,
        proxy=None,
        max_size=4096,
        ping_interval=8,
        ping_timeout=6,
    ) as ws:
        gate.begun = time.monotonic()
        print("等待本次授权测试来电，窗口 100 秒。", flush=True)
        # Report the initial heartbeat before a possible immediate RING.
        ws.send("STATE %d %d %d 0" % board.state)
        while not gate.finished:
            for event in board.events():
                for item in gate.observe(event):
                    ws.send(item)
            if gate.finished:
                break
            for _ in range(16):
                try:
                    command = gate.command(ws.recv(timeout=0))
                except TimeoutError:
                    break
                if command:
                    board.send(command)


def loopback(board, voices):
    """Check both simulated channels at real-time speed. No phone control."""
    if board.profile != "TEST" or board.state != (1, 0, 0):
        raise AudioFault("需要空闲的临时线路。")
    for rate, raw in sorted(voices.items()):
        start = time.monotonic()
        sent = checked = 0
        while checked < len(raw):
            elapsed = time.monotonic() - start
            if elapsed > len(raw) / (2 * rate) + 3:
                raise AudioFault("未收到完整回环，检查固件版本和 USB 连接。")
            if sent < len(raw) and sent / (2 * rate) <= elapsed:
                frame = raw[sent : sent + rate // 25]
                board.send("LOOP " + base64.b64encode(frame).decode("ascii"))
                sent += len(frame)
            for event in board.events():
                if event == "STATE 1 0 0":
                    continue
                if not event.startswith("ECO "):
                    raise AudioFault("线路状态改变，已停止回环检查。")
                pair = base64.b64decode(event[4:], validate=True)
                size = len(pair) // 2
                if not size or len(pair) % 4 or checked + size > sent or pair != raw[checked : checked + size] * 2:
                    raise AudioFault("回环数据与发出的声音不一致。")
                checked += size
        print(f"{rate} Hz，发送 {sent} 字节，双通道回传 {checked * 2} 字节，逐字节一致。", flush=True)


def prompt(board, gate, voices, show=print, cancelled=lambda: False):
    # Offline self-test. Count sound activity in memory, discard every frame.
    import array

    start = done = accepted = hang = active_at = last_frame = None
    rate = offset = received = sent = heard = 0
    drained = False
    missing_id = False
    gate.begun = time.monotonic()
    show(f"现在可以拨打 iPhone，{WAIT_SECONDS} 秒内有效。")
    while not gate.finished:
        if cancelled():
            raise InterruptedError()
        for event in board.events():
            before = gate.reason
            items = gate.observe(event)
            if gate.reason and gate.reason != before and not gate.finished:
                show(gate.reason)
            if gate.ring is None:
                missing_id = False
            elif not gate.matched and not missing_id and time.monotonic() - gate.ring >= 3:
                missing_id = True
                show("蓝牙已报告响铃，尚未提供号码，暂不接听。")
            for item in items:
                if item == "RING":
                    board.send(gate.command("ANSWER"))
                    accepted = time.monotonic()
                    show("测试号码已匹配，正在接听。")
                elif item == "ACTIVE":
                    active_at = time.monotonic()
                    show("手机已确认接听。")
                elif item.startswith("RATE "):
                    if offset and rate != int(item[5:]):
                        raise AudioFault("播报期间通话采样率改变。")
                    rate = int(item[5:])
                    show(f"蓝牙语音已协商为 {rate} Hz。")
                elif item == "DONE 1":
                    done = time.monotonic()
                    show("提示播完，请说话，约 5 秒后自动挂机。")
                elif item.startswith("PCM "):
                    samples = array.array("h", base64.b64decode(item[4:], validate=True))
                    size = len(samples) // 2
                    if not size or len(samples) % 2:
                        raise ValueError("音频长度无效")
                    if not received:
                        show("已收到蓝牙音频，请听完提示后说一、二、三。")
                    last_frame = time.monotonic()
                    received += size
                    if any(abs(x) > 100 for x in samples[size:]):
                        if not sent:
                            show("已检测到蓝牙送出的提示音。请听完后说一、二、三。")
                        sent += size
                    if done and sum(x * x for x in samples[:size]) > size * 150**2:
                        heard += size
        if gate.finished:
            break
        if gate.manual:
            # SCO may close moments before END on a normal hang-up.
            # Wait for END if we already requested it, never send HANG again.
            if hang and time.monotonic() - hang <= 5:
                continue
            break
        now = time.monotonic()
        if accepted and not gate.active and now - accepted > 12:
            raise TimeoutError("未确认接听")
        if not gate.active:
            continue
        if not hang and now - (last_frame if last_frame is not None else active_at) > 4:
            raise AudioFault("蓝牙音频中断。" if received else "已接通，但开发板没有收到通话音频。")
        if rate and received and not drained:
            if start is None:
                start = now
            # Never enqueue more than 80 ms ahead of the actual SCO clock.
            if offset / (2 * rate) < min(now - start, received / rate) + 0.08:
                frame = voices[rate][offset : offset + rate // 25]
                board.send("PLAY " + base64.b64encode(frame).decode("ascii"))
                offset += len(frame)
                if offset == len(voices[rate]):
                    drained = True
                    board.send("DRAIN 1")
        if not hang and ((done and now - done > 5) or now - accepted > 30):
            board.send("HANG")
            hang = now
        if hang and now - hang > 5:
            raise TimeoutError("请检查手机当前通话")
    print(
        "采样率",
        rate,
        "接收样本",
        received,
        "送出非静音帧样本",
        sent,
        "播报完成",
        bool(done),
        "播报后收音样本",
        heard,
        flush=True,
    )
    if gate.reason:
        show(gate.reason)
    return bool(rate and done and received and sent and heard and hang and gate.ended)


def load_prompts(folder):
    import wave

    result = {}
    for rate in (8000, 16000):
        with wave.open(str(folder / f"test-message-{rate}.wav"), "rb") as audio:
            if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (
                rate,
                1,
                2,
            ) or not 0 < audio.getnframes() <= 20 * rate:
                raise ValueError("仅支持不超过 20 秒的单声道测试提示音")
            result[rate] = audio.readframes(audio.getnframes())
    return result


def main():
    parser = argparse.ArgumentParser(description="博益 ESP32 临时电话验收")
    parser.add_argument("mode", choices=("status", "pair", "main", "test", "bridge", "probe", "loopback"))
    parser.add_argument("--prompts", type=Path)
    parser.add_argument("--url")
    args = parser.parse_args()
    gate = None
    if args.mode in ("test", "loopback"):
        if not args.prompts:
            parser.error("test 或 loopback 需要 --prompts 目录")
        voices = load_prompts(args.prompts)
    if args.mode in ("test", "bridge"):
        gate = Admission(getpass.getpass("本次授权来电的完整手机号码（不回显） "))
        if args.mode == "bridge":
            if not args.url:
                parser.error("bridge 需要 --url")
            token = getpass.getpass("设备凭据（不回显） ")
    with open_board() as port:
        board = Board(port)
        if not board.select(args.mode):
            print("连接未确认，请检查蓝牙状态。")
            return 1
        if args.mode == "loopback":
            loopback(board, voices)
        if gate:
            try:
                if args.mode == "test":
                    return 0 if prompt(board, gate, voices) else 1
                bridge(board, gate, args.url, token)
                return 0 if gate.active else 1
            finally:
                if gate.accepted and not gate.finished and not gate.manual:
                    board.send("TAKE")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AudioFault as exc:
        print(str(exc))
        raise SystemExit(1) from None
    except (Exception, KeyboardInterrupt) as exc:
        print("测试中止，请检查 USB、蓝牙和手机通话状态。", type(exc).__name__)
        raise SystemExit(1) from None
