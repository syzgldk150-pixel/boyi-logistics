"""Aliyun NLS WebSocket protocols. No audio or authentication material in logs."""

import asyncio
import base64
import hmac
import json
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

import httpx
from websockets.asyncio.client import connect
from .store import uid

TTS = "wss://nls-gateway-cn-beijing.aliyuncs.com/ws/v1"
ASR = "wss://nls-gateway-cn-shanghai.aliyuncs.com/ws/v1"
META = "https://nls-meta.cn-shanghai.aliyuncs.com/"


class Speech:
    def __init__(self, token, narrow, wide, *, access_id="", access_secret=""):
        self.token = token
        self.access_id, self.access_secret = access_id, access_secret
        self.expiry = 0
        self.lock = asyncio.Lock()
        self.apps = {8000: narrow, 16000: wide}

    @property
    def ready(self):
        if self.access_id or self.access_secret:
            return bool(self.access_id and self.access_secret and all(self.apps.values()))
        return bool(self.token and all(self.apps.values()))

    async def authorize(self):
        if not self.ready:
            raise ValueError("语音配置不完整")
        if not self.access_id:
            return self.token
        async with self.lock:
            if self.expiry > time.time() + 600:
                return self.token
            # Aliyun RPC v1 CreateToken. Keep the signed fields out of request URLs.
            fields = {
                "Action": "CreateToken",
                "AccessKeyId": self.access_id,
                "Version": "2019-02-28",
                "RegionId": "cn-shanghai",
                "Format": "JSON",
                "SignatureMethod": "HMAC-SHA1",
                "SignatureVersion": "1.0",
                "SignatureNonce": uid(),
                "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            canonical = urlencode(sorted(fields.items()), quote_via=quote)
            message = "POST&%2F&" + quote(canonical, safe="")
            signature = hmac.digest((self.access_secret + "&").encode(), message.encode(), "sha1")
            fields["Signature"] = base64.b64encode(signature).decode()
            try:
                async with httpx.AsyncClient(timeout=3, trust_env=False, follow_redirects=False) as client:
                    response = await asyncio.wait_for(client.post(META, data=fields), 4)
                    response.raise_for_status()
                    issued = response.json()["Token"]
                    token, expiry = issued["Id"], int(issued["ExpireTime"])
                    if not isinstance(token, str) or not token or expiry <= time.time() + 600:
                        raise ValueError("令牌无效")
            except Exception:
                raise ValueError("无法取得语音授权，请检查配置") from None
            self.token, self.expiry = token, expiry
            return token

    def frame(self, rate, task, name, payload):
        namespace = "SpeechTranscriber" if "Transcription" in name else "FlowingSpeechSynthesizer"
        return json.dumps(
            {
                "header": {
                    "appkey": self.apps[rate],
                    "message_id": uid(),
                    "task_id": task,
                    "namespace": namespace,
                    "name": name,
                },
                "payload": payload,
            }
        )

    @staticmethod
    async def message(ws, timeout=10):
        msg = await asyncio.wait_for(ws.recv(), timeout)
        if isinstance(msg, bytes):
            return "audio", msg
        event = json.loads(msg)
        header = event["header"]
        if header["status"] != 20000000:
            raise ValueError("语音服务返回异常")
        return header["name"], event.get("payload", {})

    async def synthesize(self, text, rate):
        task = uid()
        async with connect(
            TTS, additional_headers={"X-NLS-Token": await self.authorize()}, open_timeout=5, close_timeout=1, proxy=None
        ) as ws:

            def frame(name, payload):
                return self.frame(rate, task, name, payload)

            await ws.send(frame("StartSynthesis", {"voice": "xiaoyun", "format": "pcm", "sample_rate": rate}))
            if (await self.message(ws))[0] != "SynthesisStarted":
                raise ValueError("合成未启动")
            await ws.send(frame("RunSynthesis", {"text": text}))
            await ws.send(frame("StopSynthesis", {}))
            while True:
                name, data = await self.message(ws)
                if name == "SynthesisCompleted":
                    break
                if name == "audio":
                    yield data

    async def transcribe(self, rate, frames, on_event):
        task = uid()
        url = ASR + "?token=" + quote(await self.authorize(), safe="")
        async with connect(url, open_timeout=5, close_timeout=1, proxy=None) as ws:
            await ws.send(
                self.frame(
                    rate,
                    task,
                    "StartTranscription",
                    {
                        "format": "pcm",
                        "sample_rate": rate,
                        "enable_intermediate_result": True,
                        "enable_punctuation_prediction": True,
                        "max_sentence_silence": 800,
                    },
                )
            )
            if (await self.message(ws))[0] != "TranscriptionStarted":
                raise ValueError("识别未启动")

            async def pump():
                buf = bytearray()
                while True:
                    buf.extend(await frames.get())
                    if len(buf) >= rate // 12:
                        await ws.send(bytes(buf))
                        buf.clear()

            sender = asyncio.create_task(pump())
            try:
                while True:
                    if sender.done():
                        sender.result()
                    name, payload = await self.message(ws, 40)
                    if name in ("SentenceBegin", "SentenceEnd"):
                        await on_event(name, payload.get("result", ""))
            finally:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
