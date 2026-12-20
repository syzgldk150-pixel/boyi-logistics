"""Isolate live knowledge traffic from the serial and WSS heartbeat loops."""

import json
import queue
import re
import threading
import time

from .link import Link, join
from .maxkb import Book, ID, LabError, MaxKB, ensure_memory


class LabLink(Link):
    def __init__(self, *, preview=False):
        self.preview = preview
        self.searches = queue.Queue(maxsize=2)
        self.paused = False
        self.acknowledged = False
        self.reason = "知识检索已暂停，请检查连接和发布版本，重新手动开启。"
        self.pause_lock = threading.Lock()
        self.probing = 0
        self.last_memory = 0
        ensure_memory()
        self.client = MaxKB.load()
        super().__init__()
        threading.Thread(target=self.worker, args=(self.retrieve,), daemon=True).start()

    def open(self):
        ws = join("LABTEST" if self.preview else "LAB")
        try:
            self.book = Book(ws.recv(timeout=5))
            self.book.verify(self.client)
            ws.send("KBREADY " + self.book.version)
            if ws.recv(timeout=5) != "KBOK " + self.book.version:
                raise LabError("未获得本版知识授权，AI 电话已暂停。")
            self.last_verified = time.monotonic()
            return ws
        except Exception:
            ws.close()
            raise

    def pause(self, error=None):
        with self.pause_lock:
            if error is None:
                self.acknowledged = True
            if self.paused:
                return
            self.paused = True
            self.pause_time = time.monotonic()
            if error:
                self.reason = str(error)
                self.outbox.put_nowait("KBDOWN")
            # Discard in-flight business speech. After PAUSE only the backend's
            # handover actions belong to this call.
            while True:
                try:
                    self.inbox.get_nowait()
                except queue.Empty:
                    break

    def close(self):
        # Deliver queued TAKEN/MANUAL, END or KBDOWN before closing the WSS.
        if not self.stopped.is_set():
            sent = threading.Event()
            try:
                self.outbox.put_nowait(sent)
                sent.wait(0.4)
            except queue.Full:
                pass
        super().close()

    def dispatch(self, text):
        if text == "PAUSE":
            self.pause()
        elif text.startswith("SEARCH "):
            if not self.paused:
                self.searches.put_nowait(text)
        elif self.preview:
            raise LabError("试问连接拒绝电话指令。")
        elif re.fullmatch("[0-9a-f]{16} ANSWER", text):
            if not self.paused:
                self.searches.put_nowait(text)
        elif not self.paused or self.acknowledged:
            super().dispatch(text)

    def search(self, text):
        data = json.loads(text[7:])
        if not ID.fullmatch(data["id"]) or data["version"] != self.book.version:
            raise ValueError()
        query = data["query"]
        if not isinstance(query, str) or not 1 <= len(query) <= 200 or re.search(r"\d{5}", query):
            raise ValueError()
        refs = self.book.lookup(self.client, query)
        if not self.paused and not self.stopped.is_set():
            self.outbox.put_nowait(
                "HITS "
                + json.dumps(
                    {
                        "id": data["id"],
                        "version": self.book.version,
                        "refs": refs,
                    },
                    separators=(",", ":"),
                )
            )

    def retrieve(self):
        while not self.stopped.is_set() and not self.paused:
            try:
                item = self.searches.get(timeout=0.2)
            except queue.Empty:
                if time.monotonic() - self.last_verified < 10:
                    continue
                item = ""
            if self.stopped.is_set() or self.paused:
                return
            try:
                self.probing = time.monotonic()
                if item.startswith("SEARCH "):
                    self.search(item)
                else:
                    # Re-check the real query path immediately before each answer.
                    self.book.verify(self.client)
                    self.last_verified = time.monotonic()
                    if item and not self.paused and not self.stopped.is_set():
                        super().dispatch(item)
            except LabError as exc:
                self.pause(exc)
            except Exception:
                self.pause(LabError("无法确认检索来源，AI 电话已暂停。"))
            finally:
                self.probing = 0

    def check(self):
        super().check()
        now = time.monotonic()
        if not self.paused and now - self.last_memory >= 1:
            self.last_memory = now
            try:
                ensure_memory()
            except LabError as exc:
                self.pause(exc)
        if not self.paused and self.probing and now - self.probing > 2.5:
            self.pause(LabError("检索未及时完成，AI 电话已暂停。"))
        if self.paused and (self.preview or (not self.acknowledged and now - self.pause_time > 3)):
            raise LabError(self.reason)

    def allow_answer(self):
        self.check()
        ensure_memory()
        if self.paused or self.preview or time.monotonic() - self.last_verified > 3:
            raise LabError(self.reason)
