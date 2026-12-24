"""Closed, model-free tracking requests shared by Console, Feishu and WeChat."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent.tracking_number_validation import TrackingNumberValidation, validate_tracking_number

MAX_TICKETS = 5
TRACKING_READ_SECONDS = 15
_CARRIER = r"(?:韵达(?:快运)?|百世(?:快运)?|融辉)"
_BILL = re.compile(r"[A-Za-z0-9]+")
# Parse the *whole* utterance. Never search arbitrary instructions for a verb
# or strip everything except the numbers: either could turn a write into a read.
_PREFIX = re.compile(
    rf"{_CARRIER}?(?:麻烦|请问|请|我想|想|现在)?(?:帮我|帮忙|给我)?"
    r"(?P<ask>查询一下|查一下|查一查|查下|查查|查询|查看|查|看一下|看下|看看)?"
    rf"(?:这几票|这几单|这些|这票|这个|这单)?{_CARRIER}?(?:的)?"
    r"(?P<topic>签收状态|签收情况|签收记录|物流轨迹|物流状态|物流信息|物流|快递|"
    r"快递单号?|物流单号?|运单号?|单号|货单|轨迹|查件|件|签收查询|签收)?"
    rf"(?:查询)?(?:是|为)?[:：，,]?{_CARRIER}?[:：]?"
)
_SUFFIX = re.compile(
    rf"[，,]?{_CARRIER}?(?:的)?(?:这票|这单|这个件)?(?:现在|目前|最新)?"
    r"(?P<topic>(?:物流|快递|货|件)?(?:到哪(?:里|儿)?了?|在哪(?:里|儿)?了?)|"
    r"(?:物流|运单)?(?:状态|轨迹|进度|情况|信息)|物流|什么状态|"
    r"签收(?:状态|情况|记录)|(?:是否|有没有|有没|是不是)(?:已经|已)?签收了?|"
    r"(?:已经|已)?签(?:收)?了?(?:吗|没(?:有)?|嘛)|有签收记录吗)"
    r"(?:呢|呀|啊|了没|怎么样|如何)?"
)
_SEPARATOR = re.compile(rf"(?:[\s,，、;；]+|\s*(?:和|以及|还有)\s*)(?:{_CARRIER}[:：]?\s*)?")
_MISSING = "请提供运单号，例如“查韵达 977808459 到哪了”。多票请写明同一个平台。"
_ONE_PLATFORM = "请明确指定一个平台（韵达、百世或融辉），不同平台请分开发送。"


@dataclass(frozen=True)
class TransportShortcut:
    tickets: tuple[TrackingNumberValidation, ...] = ()
    clarification: str = ""
    sign_status: bool = False


def parse_transport_shortcut(message: str) -> TransportShortcut | None:
    """Recognize only complete tracking questions or a request needing clarification."""
    text = message.strip().rstrip("。?？!！").strip()
    if not text:
        return None
    codes = list(_BILL.finditer(text))
    if any(not _SEPARATOR.fullmatch(text[a.end():b.start()]) for a, b in zip(codes, codes[1:])):
        return None
    head = re.sub(r"\s", "", text[:codes[0].start()] if codes else text)
    tail = re.sub(r"\s", "", text[codes[-1].end():]) if codes else ""
    if not codes and re.search("这票|这单|这个|这几|这些", head):
        # A follow-up may refer to a previously discussed waybill. Only
        # the conversation layer can resolve that reference from history.
        return None
    if not codes and (question := _SUFFIX.search(head)) and question.end() == len(head):
        head, tail = head[:question.start()], question.group()
    prefix = _PREFIX.fullmatch(head)
    if prefix is None or (tail and not _SUFFIX.fullmatch(tail)):
        return None
    carriers = {name.removesuffix("快运") for name in re.findall(_CARRIER, text)}
    topic, ask = prefix["topic"], prefix["ask"]
    if topic == "签收" and not (ask and ask.startswith("查")):
        return None
    if not codes:
        if tail or topic or (carriers and ask):
            return TransportShortcut(clarification=_MISSING)
        return None
    if not (tail or topic or carriers):
        # A generic question such as “查一下 AI” or “查 2026” does not
        # identify a shipment. Leave it to the existing conversation.
        if any(not (code.group().upper().startswith(("R", "200"))
                    or (code.group().isdigit() and len(code.group()) >= 9)) for code in codes):
            return None
    if not (tail or topic or ask or carriers):
        # A comma-separated list of plausible bills is ambiguous. Short
        # numeric pairs remain available to the pre-existing quote parser.
        if len(codes) == 1 or any(len(code.group()) < 9 for code in codes):
            return None
    if len(codes) > MAX_TICKETS:
        return TransportShortcut(clarification=f"每次最多查询 {MAX_TICKETS} 票，请分批发送。")
    if len(carriers) > 1 or (len(codes) > 1 and not carriers):
        return TransportShortcut(clarification=_ONE_PLATFORM)
    carrier = next(iter(carriers), "")
    if not carrier and re.fullmatch(r"1[3-9][0-9]{9}", codes[0].group()):
        return TransportShortcut(clarification="该号码可能是手机号，请核对运单号并明确指定平台。")
    if any(len(code.group()) > 40 for code in codes):
        return TransportShortcut(clarification="单号过长，请核对并分隔每个运单号。本次未查询。")
    tickets = tuple(validate_tracking_number(code.group(), provider_hint=carrier) for code in codes)
    for index, ticket in enumerate(tickets, 1):
        if not ticket.ok:
            return TransportShortcut(clarification=f"第 {index} 票{ticket.error} 本次未查询。")
        if ticket.provider not in {"ronghui", "best", "yunda"}:
            return TransportShortcut(clarification=_ONE_PLATFORM)
    if len({ticket.tracking_number for ticket in tickets}) != len(tickets):
        return TransportShortcut(clarification="单号有重复，请核对后重新发送。本次未查询。")
    return TransportShortcut(tickets=tickets, sign_status="签" in head + tail)
