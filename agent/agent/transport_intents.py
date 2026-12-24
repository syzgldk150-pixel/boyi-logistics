"""Closed, text-only routing for exact receipts and human-only transport requests."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from agent.tracking_number_validation import validate_tracking_number
from shared.waybill_codes import is_child_like_tracking

_HUMAN_ACTION = re.compile(
    r"(?:确认|正式|提交|自动|直接|继续|立即|现在|替我|帮我|按.{1,12}价(?:格)?|可以就)(?:把这票)?(?:开单|出单|下单)"
    r"(?!(?:草稿|预填|资料|信息|时间|日期|记录))"
    r"|(?:判断|决定|确定|确认)(?:一下)?(?:是否|能否|可以|要不要)(?:正式)?(?:开单|出单)"
    r"|(?:开单|出单)(?:最后一步|页面)?(?:帮我)?(?:点击|点|按)(?:下)?(?:提交|确认)"
    r"|(?:货款|代收(?:款|金额)?|运费|到付(?:金额)?|价格|保价费|现金|金额)(?:给我|帮我)?(?:调成|调到|调低|调高|改为|改成|设为|付给|转给|退给)"
    r"|(?:判断|决定|确认|批准|接受|同意)(?:一下)?(?:系统)?(?:运费|价格|报价|定价)"
    r"|(?:改|调|设置|取消|减免|代付|支付|收取)(?:一下|掉|低|高|成)?(?:这票的?)?(?:运费|代收款|保价费|价格|到付款|货款)"
    r"|(?:^|请|直接|帮忙|给我|替我|帮我|立即|自动|代为|然后|之后|完后|和|并|去|先|再|马上|[，,。])"
    r"(?:给.{1,12}?)?(?:转账|付款|支付|打款|收款|退款|扣款|提现|充值|转款|垫付|结清|改价|调价)(?!(?:记录|状态|明细|查询|方式|了[吗么]))"
    r"|(?:开单|出单)(?:并|后)?(?:提交|确认|付款|支付)|(?:转账|付款|支付|打款|退款|收款)\d+(?:元|块)"
)
_HUMAN_REPLY = "资金操作、价格判断和正式开单请本人在原平台处理。本次没有执行。"
_PERIODS = {"今天": "today", "今日": "today", "昨天": "yesterday", "昨日": "yesterday",
            "近7天": "last_7_days", "近七天": "last_7_days", "最近7天": "last_7_days", "最近七天": "last_7_days"}
_PROVIDERS = {"韵达": "yunda", "融辉": "ronghui", "百世": "best", "百世快运": "best"}
_DIRECTIONS = {"寄件": "send", "寄方": "send", "派件": "receive", "派方": "receive"}
# Dates, platform and direction must be explicit. Do not accept free text in
# between, or concatenate two numbers separated by spaces.
_RECEIPT = re.compile(
    r"(?:请|麻烦)?(?:帮我|帮忙)?(?:查一下|查下|查询|查看|查|看看)?\s*"
    r"(?P<period>今天|今日|昨天|昨日|最?近[7七]天)?\s*(?:的)?\s*"
    r"(?P<platform>韵达|融辉|百世快运|百世)?\s*"
    r"(?:(?:运单号?|单号)?\s*(?P<before>[a-zA-Z0-9]{1,40})\s*的?\s*)?"
    r"(?P<direction>寄件|寄方|派件|派方)?回单(?:状态|情况)?"
    r"[\s：:]*?(?:(?:运单号?|单号)?\s*(?P<after>[a-zA-Z0-9]{1,40}))?[？?。！!]*"
)


@dataclass(frozen=True)
class LocalReply:
    text: str


@dataclass(frozen=True)
class ReceiptLookup:
    platform: str
    direction: str
    period: str
    waybill_no: str


def parse_transport_intent(message: str) -> LocalReply | ReceiptLookup | None:
    text = message.strip()
    if _HUMAN_ACTION.search(re.sub(r"\s+", "", text)):
        return LocalReply(_HUMAN_REPLY)
    if "回单" not in text or len(text) > 160:
        return None
    match = _RECEIPT.fullmatch(re.sub(r"\s+", " ", text))
    if not match:
        return None
    platform = _PROVIDERS.get(match["platform"])
    direction = _DIRECTIONS.get(match["direction"])
    period = _PERIODS.get(match["period"])
    if platform == "best" or (platform == "yunda" and direction == "receive"):
        return LocalReply("目前只支持融辉寄件、派件回单和韵达寄件回单。没有查询其他平台。")
    if match["before"] and match["after"]:
        return LocalReply("回单查询请一次只提供一个主单号。")
    number = match["before"] or match["after"]
    if not number and period and platform and direction:
        return LocalReply("按票查询回单还需要一个主单号。")
    if not number and period and not platform and not direction:
        # Leave broader date reports to the existing business-action flow.
        return None
    if not (number and platform and direction and period):
        return LocalReply("请同时说明日期（今天、昨天或近7天）、平台、寄件或派件和主单号。例如“查今天融辉派件回单 主单号”。")
    ticket = validate_tracking_number(number, provider_hint=platform)
    if not ticket.ok or (platform == "ronghui" and is_child_like_tracking(ticket.tracking_number)):
        return LocalReply("请核对平台和主单号，回单查询仅支持主单。")
    return ReceiptLookup(platform, direction, period, number)


def reply_transport_intent(intent, *, actor, message, request_id, business_actions, handbook_provider):
    from agent.harness.sidecar import SidecarResult

    if isinstance(intent, LocalReply):
        return SidecarResult(intent.text, 0)
    if not isinstance(intent, ReceiptLookup) or business_actions is None:
        return SidecarResult("回单查询服务暂不可用，本次没有查询。", 0, audit_error_code="RECEIPT_UNAVAILABLE")
    turn = business_actions.turn(actor, request_id)
    text, decision = turn.execute(
        "biz_query_receipts", asdict(intent), message=message, exact_receipt=True,
        handbook=handbook_provider() if handbook_provider else None,
    )
    return SidecarResult(text, int(decision.decision == "EXECUTE"), decisions=(decision,),
                         audit_error_code="RECEIPT_QUERY_FAILED" if decision.decision == "REJECT" else None)
