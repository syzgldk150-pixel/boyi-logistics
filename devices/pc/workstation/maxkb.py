"""MaxKB V3 retrieval using a loopback-only, per-user API key.

Only approved question references can leave this process. Paragraph content is
checked against the published question and is never used as a spoken answer.
"""

import ctypes
import http.client
import json
import math
import os
import re
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID

from . import ROOT
from .link import crypt
from .loopback import HOST, PORT, verify_owner

ENDPOINT = "/chat/api/v3/knowledge/{}/retrieve"
ORIGIN = f"http://{HOST}:{PORT}"
CONFIG = ROOT / "state" / "maxkb.dat"
ID = re.compile("[0-9a-f]{32}")
GUID = re.compile("[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
MAX_REPLY = 256 * 1024
MIN_FREE = 2 * 1024**3


class LabError(RuntimeError):
    """Only fixed diagnostic strings may be passed to the desktop."""


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint32),
        ("load", ctypes.c_uint32),
        ("total", ctypes.c_uint64),
        ("available", ctypes.c_uint64),
        ("rest", ctypes.c_uint64 * 5),
    ]


def free_memory():
    state = MemoryStatus()
    state.size = ctypes.sizeof(state)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        raise OSError("GlobalMemoryStatusEx")
    return state.available


def ensure_memory():
    try:
        available = free_memory()
    except Exception:
        raise LabError("无法确认系统可用内存，AI 电话已暂停。") from None
    if type(available) is not int or available < MIN_FREE:
        raise LabError("系统可用内存不足 2 GiB，AI 电话已暂停。")


def check_owner(address=None):
    try:
        verify_owner(address)
    except Exception:
        raise LabError("本机检索端口不属于本包虚拟机，未发送授权。请检查虚拟机和端口。") from None


def knowledge_id(value):
    value = value.strip()
    if value.startswith(ORIGIN + "/"):
        prefix, suffix = ENDPOINT.split("{}")
        if not value.startswith(ORIGIN + prefix) or not value.endswith(suffix):
            raise LabError("MaxKB 检索地址格式不正确。")
        value = value.removeprefix(ORIGIN + prefix).removesuffix(suffix)
    value = value.lower()
    if not GUID.fullmatch(value) and not ID.fullmatch(value):
        raise LabError("请输入本机 MaxKB 的知识库 ID 或完整检索地址。")
    return str(UUID(value))


def write_private(path: Path, content: bytes):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix("." + os.urandom(8).hex() + ".tmp")
    try:
        with tmp.open("xb") as fp:
            fp.write(content)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class MaxKB:
    def __init__(self, value, key):
        self.knowledge = knowledge_id(value)
        if not re.fullmatch(r"[!-~]{16,1024}", key):
            raise LabError("请检查 MaxKB 对话用户的 API Key。")
        self._key = key

    def save(self):
        sealed = crypt(json.dumps([self.knowledge, self._key]).encode(), True)
        write_private(CONFIG, sealed)

    @classmethod
    def load(cls):
        check_owner()
        try:
            return cls(*json.loads(crypt(CONFIG.read_bytes(), False)))
        except Exception:
            raise LabError("请先在本机配置 MaxKB 知识库和对话用户授权。") from None

    def query(self, question, timeout=2.0):
        ensure_memory()
        start = time.monotonic()
        payload = json.dumps(
            {
                "query_text": question,
                "image_list": [],
                "top_number": 5,
                "similarity": 0,
                "search_mode": "embedding",
            }
        ).encode()
        # Explicit HTTPConnection never follows redirects or system proxy settings.
        try:
            with closing(http.client.HTTPConnection(HOST, PORT, timeout=timeout)) as conn:
                # Verify the established connection as well as the listening PID.
                # Never reconnect between this check and the credentialed request.
                conn.connect()
                conn.auto_open = False
                check_owner(conn.sock.getsockname())
                conn.request(
                    "POST",
                    ENDPOINT.format(self.knowledge),
                    payload,
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + self._key,
                    },
                )
                response = conn.getresponse()
                if response.status in (401, 403):
                    raise LabError("MaxKB 拒绝检索，请核对专用用户权限及知识库检索开关。")
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    raise LabError("本机 MaxKB 检索接口异常，请检查版本、知识库和服务状态。")
                raw = response.read(MAX_REPLY + 1)
                if len(raw) > MAX_REPLY or time.monotonic() - start > timeout:
                    raise ValueError()
                data = json.loads(raw)
            if not isinstance(data, dict) or data.get("knowledge_id") != self.knowledge:
                raise ValueError()
            hits = data.get("hits")
            if not isinstance(hits, list) or len(hits) > 5:
                raise ValueError()
            for hit in hits:
                citation = hit["citation"]
                if citation["knowledge_id"] != self.knowledge:
                    raise ValueError()
                for field in ("paragraph_id", "document_id"):
                    if not isinstance(hit[field], str) or not hit[field] or citation[field] != hit[field]:
                        raise ValueError()
                if not isinstance(hit["title"], str) or not isinstance(hit["content"], str):
                    raise ValueError()
                if type(hit["similarity"]) not in (float, int) or not math.isfinite(hit["similarity"]):
                    raise ValueError()
            return hits
        except LabError:
            raise
        except Exception:
            raise LabError("MaxKB 检索超时、连接失败或结果无法核实，AI 电话已暂停。") from None


class Book:
    def __init__(self, text):
        try:
            if not text.startswith("BOOK "):
                raise ValueError()
            data = json.loads(text[5:])
            self.version = data["version"]
            items = data["items"]
            if not ID.fullmatch(self.version) or not isinstance(items, list) or not 1 <= len(items) <= 83:
                raise ValueError()
            self.questions = {}
            for row in items:
                ref, question = row["ref"], row["question"]
                if not ID.fullmatch(ref) or ref in self.questions or not isinstance(question, str):
                    raise ValueError()
                question = " ".join(question.split())
                if not 1 <= len(question) <= 200:
                    raise ValueError()
                self.questions[ref] = question
        except Exception:
            raise LabError("未收到有效的已发布知识清单，请检查后台版本和发布状态。") from None

    def markdown(self):
        # MaxKB's default Markdown importer separates level-one headings.
        return "\n".join(f"# BOYI-{self.version}-{ref}\n\n问：{question}\n" for ref, question in self.questions.items())

    def lookup(self, client, query):
        refs = []
        for hit in client.query(query):
            title = hit["title"].strip()
            ref = title.removeprefix(f"BOYI-{self.version}-")
            if ref == title or ref not in self.questions or hit["content"].strip() != "问：" + self.questions[ref]:
                raise LabError("检索内容与当前发布版本不一致，请重新导入本版问题清单。")
            if ref in refs:
                raise LabError("MaxKB 中存在重复条目，请核对专用知识库。")
            refs.append(ref)
        return refs

    def verify(self, client):
        ref = next(iter(self.questions))
        if ref not in self.lookup(client, self.questions[ref]):
            raise LabError("知识库未命中当前发布版本，请先导入问题清单并等待向量化完成。")
