"""Optional private WSS. Never use the system proxy or serialize plaintext credentials."""

import ctypes
import json
import queue
import re
import socket
import threading
import time
from urllib.parse import urlsplit

from . import ROOT

BINDING = ROOT / "state/pairing.dat"
PEER = "100.107.181.3"


def crypt(payload, protect):
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    src = ctypes.create_string_buffer(payload)
    source, dest = Blob(len(payload), ctypes.addressof(src)), Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)):
        raise OSError("无法访问本机授权")
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dest.data))


def connect(url, *, max_size=4096):
    from websockets.sync.client import connect as open_socket

    address = urlsplit(url)
    if (
        address.scheme != "wss"
        or not re.fullmatch(r"boyi-a\.[a-z0-9-]+\.ts\.net", address.hostname or "")
        or address.username is not None
        or address.password is not None
        or address.port not in (443, None)
        or address.query
        or address.fragment
        or address.path != "/voice/v1/local"
    ):
        raise ValueError("仅接受指定的 Tailscale WSS 地址")
    # A fixed destination and certificate hostname prevent DNS redirects.
    stream = socket.create_connection((PEER, 443), timeout=4)
    try:
        stream.settimeout(None)
        return open_socket(
            url,
            sock=stream,
            server_hostname=address.hostname,
            proxy=None,
            open_timeout=5,
            close_timeout=1,
            max_size=max_size,
            compression=None,
            ping_interval=5,
            ping_timeout=5,
        )
    except Exception:
        stream.close()
        raise


def pair(url, code):
    if not re.fullmatch("[A-F0-9]{16}", code):
        raise ValueError("配对码格式错误")
    with connect(url) as ws:
        ws.send("PAIR " + code)
        response = ws.recv(timeout=5)
        if not re.fullmatch("BOUND [a-f0-9]{64}", response):
            raise ValueError("配对失败")
        sealed = crypt(json.dumps([url, response[6:]]).encode(), True)
        BINDING.parent.mkdir(exist_ok=True)
        tmp = BINDING.with_suffix(".new")
        tmp.write_bytes(sealed)
        tmp.replace(BINDING)


def join(mode):
    url, key = json.loads(crypt(BINDING.read_bytes(), False))
    ws = connect(url, max_size=4096 if mode == "JOIN" else 128 * 1024)
    try:
        ws.send(mode + " " + key)
        if ws.recv(timeout=5) != "READY":
            raise ValueError("工作站未就绪")
        return ws
    except Exception:
        ws.close()
        raise


class Link:
    paused = False

    def open(self):
        return join("JOIN")

    def __init__(self):
        self.outbox = queue.Queue(maxsize=150)
        self.inbox = queue.Queue(maxsize=60)
        self.stopped = threading.Event()
        self.ws = self.open()
        self.last = time.monotonic()
        for target in [self.read, self.write]:
            threading.Thread(target=self.worker, args=(target,), daemon=True).start()

    def worker(self, fn):
        try:
            fn()
        except Exception:
            self.stopped.set()

    def close(self):
        self.stopped.set()
        self.ws.close()

    def read(self):
        while not self.stopped.is_set():
            text = self.ws.recv(timeout=6)
            if text == "PONG":
                self.last = time.monotonic()
            else:
                self.dispatch(text)

    def dispatch(self, text):
        self.inbox.put_nowait(text)

    def write(self):
        last = 0
        while not self.stopped.is_set():
            if time.monotonic() - last >= 1:
                self.ws.send("PING")
                last = time.monotonic()
            try:
                frame = self.outbox.get(timeout=0.1)
                if isinstance(frame, threading.Event):
                    frame.set()
                else:
                    self.ws.send(frame)
            except queue.Empty:
                pass

    def check(self):
        if self.stopped.is_set() or time.monotonic() - self.last > 5:
            raise ConnectionError("连接中断")

    def send(self, tag, event):
        self.check()
        self.outbox.put_nowait(tag + " " + event)
