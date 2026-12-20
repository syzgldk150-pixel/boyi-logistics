"""Connection-scoped MaxKB retrieval. Only the Agent owns publishable answers."""

import asyncio
import hashlib
import json
import re
import time

from .dialogue import HUMAN, public_choices, select_answer
from .store import encode, uid

# Never send raw transcripts, addresses, contact details or a whole chat to MaxKB.
# Each term is a public topic, not an answer or permission to perform an operation.
TOPICS = (
    ("代取|代领|代提|代拿|替.*[领取提拿]|帮.*[领取提拿]|家人|亲戚|朋友|弟弟|姐姐|别人|他人", "他人代领"),
    ("委托|授权", "委托授权"),
    ("证件|身份证|凭证|提货码|取件码|手续|材料|要带|需要带|带什么|短信", "提货凭证"),
    ("几点|上班|下班|关门|开门|时间|营业|什么时候|午休|晚上|早上|中午", "营业时间"),
    ("周末|星期[六天日]|周[六日]|节假|放假|春节|假期", "周末节假日营业"),
    ("位置|地点|在哪|哪里|哪儿|地址|导航|怎么去|怎么走|路线|发个定位", "提货地址"),
    ("电话|联系方式|联系你|联系网点|打给", "网点电话"),
    ("停车|车位", "停车"),
    ("自提|取件|拿货|提货|取货|领货|领件", "自提取货"),
    ("上门|配送|送货|送到|派送|送不送", "送货上门范围"),
    ("存放|暂存|保管|存几天|放多久|能放|保留几天", "暂存期限"),
    ("验货|拆开|开箱|签收", "验货签收"),
    ("包装|打包|木架", "包装要求"),
    ("寄件|发货|托运|寄货", "寄件流程"),
    ("发票|开票", "开具发票"),
    ("装卸|卸货|搬运|叉车", "装卸搬运"),
    ("改地址|改收件|改派", "更改收货信息"),
)
UNSAFE = re.compile(
    r"[A-Za-z0-9０-９@]|[零〇一二两三四五六七八九幺]{4,}|"
    "我叫|我姓|姓名|收件人是|身份证号|手机号是|小区|栋|单元|门牌|号楼|号房|先生|女士|街道|弄堂|住在|路口"
)
ID = re.compile("[a-f0-9]{32}")
TIMEOUT = 3


def topic(text, choices):
    # Reuse the published wording for custom topics, never an unreviewed utterance.
    normalized = re.sub(r"[\s，。！？?!,.]", "", text)
    for candidate in choices.values():
        question = candidate["question"]
        if normalized and normalized == re.sub(r"[\s，。！？?!,.]", "", question):
            return question
    return " ".join(label for pattern, label in TOPICS if re.search(pattern, text))


def catalog(book, version):
    if not isinstance(version, str) or not ID.fullmatch(version):
        raise ValueError("请先审核发布客服知识")
    result = {}
    for index, item in enumerate(public_choices(book)):
        question = item["question"]
        # Published questions are public material. Don't export entries with identifiers.
        if UNSAFE.search(question) or any(ord(ch) < 32 for ch in question):
            raise ValueError("请检查已发布问答，移除问题中的个人资料、编号或换行")
        ref = hashlib.sha256(f"{version}/{index}/{question}".encode()).hexdigest()[:32]
        result[ref] = item
    return result


class Lab:
    """One private socket, one published snapshot and at most one outstanding query."""

    def __init__(self, owner, issuer, book, version, preview):
        self.owner, self.issuer, self.preview = owner, issuer, preview
        self.book, self.version = book, version
        self.choices = catalog(book, version)
        self.ready = self.testing = False
        self.reason = ""
        self.pending = None
        self.last_hits = 0
        self.last_query = ""

    def manifest(self):
        items = [{"ref": ref, "question": item["question"]} for ref, item in self.choices.items()]
        return "BOOK " + encode(dict(version=self.version, items=items))

    def status(self):
        state = "syncing"
        if self.reason:
            state = "paused"
        elif self.ready:
            state = "busy" if self.testing or self.owner.call else "ready"
        return dict(state=state, reason=self.reason, version=self.version, preview=self.preview)

    def stop(self, reason):
        self.ready = False
        self.reason = reason
        if self.pending and not self.pending[1].done():
            self.pending[1].set_result(None)

    async def pause(self, reason):
        if self.reason:
            return
        self.stop(reason)
        owner = self.owner
        if owner.lab is not self:
            return
        owner.lab_error = reason
        if not owner.online:
            return
        call = owner.call
        if call and not call.active:
            call.authorized = False
        await asyncio.wait_for(owner.ws.send_text("PAUSE"), 2)
        if call and call is owner.call and call.active and not call.ending:
            await call.handoff(reason)

    def _current(self):
        with self.owner.store.tx() as tx:
            version = tx.one("SELECT published FROM voice_settings WHERE id=1")["published"]
        return version == self.version and self.owner.allowed(self.issuer) and not self.owner.service.hold()

    async def verify(self):
        if self.reason or self.owner.lab is not self or not self.owner.online:
            raise ValueError(self.reason or "本地知识库已断开")
        try:
            current = await asyncio.to_thread(self._current)
        except Exception:
            current = False
        if not current:
            await self.pause("知识版本或授权已变化，请重新核验工作站")
        if self.reason or self.owner.lab is not self or not self.owner.online:
            raise ValueError(self.reason or "本地知识库已断开")

    async def event(self, text):
        if text == "KBDOWN":
            await self.pause("MaxKB 不可用，AI 电话已暂停，请检查后手动重新开启")
        elif text.startswith("KBREADY "):
            if self.ready or text != "KBREADY " + self.version:
                await self.pause("检索版本不匹配，请重新同步")
                return
            await self.verify()
            await asyncio.wait_for(self.owner.ws.send_text("KBOK " + self.version), 2)
            self.ready = not self.reason
        elif text.startswith("HITS "):
            try:
                data = json.loads(text[5:])
            except (ValueError, RecursionError):
                data = None
            if not isinstance(data, dict) or not isinstance(data.get("id"), str):
                await self.pause("检索响应格式错误")
                return
            if not self.pending or self.pending[0] != data["id"] or self.pending[1].done():
                return  # Interrupted turn or already completed request.
            refs = data.get("refs")
            if (
                set(data) != {"id", "version", "refs"}
                or data["version"] != self.version
                or not isinstance(refs, list)
                or len(refs) > 5
                or any(not isinstance(ref, str) or ref not in self.choices for ref in refs)
                or len(set(refs)) != len(refs)
            ):
                await self.pause("检索结果版本或来源无效，请检查本地知识库")
                return
            self.pending[1].set_result(refs)
        else:
            raise ValueError("无效的检索事件")

    async def search(self, query):
        if not self.ready or self.pending:
            raise ValueError("本地知识库未就绪或正忙")
        await self.verify()
        if self.pending:
            raise ValueError("本地知识库正忙")
        request_id = uid()
        future = asyncio.get_running_loop().create_future()
        self.pending = request_id, future
        try:
            frame = "SEARCH " + encode(dict(id=request_id, version=self.version, query=query))
            try:
                await asyncio.wait_for(self.owner.ws.send_text(frame), 2)
                refs = await asyncio.wait_for(future, TIMEOUT)
            except Exception:
                await self.pause("MaxKB 检索中断或超时，AI 电话已暂停")
                raise ValueError(self.reason) from None
            if refs is None:
                raise ValueError(self.reason)
            await self.verify()
            self.last_hits = len(refs)
            return [self.choices[ref] for ref in refs]
        finally:
            self.pending = None

    async def answer(self, text, session, context):
        call = self.owner.call
        turn = call.serial if call else None
        self.last_hits = 0
        query = self.last_query = topic(text, self.choices)
        if not query:
            await self.verify()
            return ""
        choices = await self.search(query)
        if not choices:
            return ""
        result = await select_answer(self.owner.gateway, self.book, query, session, context, choices=choices)
        # A publish, revocation, disconnection or manual takeover can race model inference.
        await self.verify()
        if call and (call is not self.owner.call or call.manual or call.done or call.serial != turn):
            return ""  # Never add an interrupted answer to the next turn's context.
        return result

    async def trial(self, data):
        if not self.preview or not self.ready or self.testing:
            raise ValueError("请先在工作站开启空闲的 MaxKB 试问连接")
        if data.get("published") != self.version:
            raise ValueError("已发布知识发生变化，请刷新页面")
        text = data.get("text")
        if (
            set(data) - {"text", "published", "request_id"}
            or not isinstance(text, str)
            or not 1 <= len(text) <= 200
            or not re.fullmatch(r"[一-鿿，。！？、；：“”‘’（）…\s?!,.]+", text)
            or not re.search("[一-鿿]", text)
            or UNSAFE.search(text)
        ):
            raise ValueError("请输入不含个人资料、号码和单号的中文通用问题（1 至 200 字）")
        self.testing = True
        started = time.monotonic()
        self.last_hits = 0
        try:
            if HUMAN.search(text):
                await self.verify()
                reply = ""
            else:
                reply = await self.answer(text, "labtry", [])
            return dict(
                reply=reply or "没有可靠的已发布答案，实际来电将转人工",
                action="answer" if reply else "handoff",
                published=self.version,
                hits=self.last_hits,
                elapsed_ms=round((time.monotonic() - started) * 1000),
            )
        finally:
            self.testing = False
