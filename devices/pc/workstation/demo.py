"""Deterministic practice dialogue, never looks up or acknowledges real shipments."""

import re

GREETING = "您好，我是博益物流智能客服。这是离线演练，不录音。您可以体验模拟查单。"
DIGITS = str.maketrans("零〇一幺二两三四五六七八九", "0011223456789")
SAMPLE = "12345678"


class Demo:
    def __init__(self):
        self.confirm = False
        self.misses = 0

    def answer(self, text):
        clean = re.sub(r"[\s，,。-]", "", text.translate(DIGITS))
        if re.search("人工|接管|投诉|赔偿|破损|拒绝|不录|不要录|别录|不想录|不许录|转接", clean):
            return "已停止演练，请使用手机听筒继续通话。", "take"
        if re.search("再见|挂了|结束|拜拜", clean):
            return "感谢参与本次演练，再见。", "close"
        if self.confirm:
            self.confirm = False
            if re.fullmatch("是|是的|对|对的|确认|没错|正确|对没错|嗯对", clean):
                return "模拟运单的最新状态为运输中。您还想咨询什么？", "reply"
        digits = re.findall("[0-9]+", clean)
        if digits == [SAMPLE]:
            self.confirm = True
            return "请确认，模拟单号是一二三四五六七八，对吗？", "reply"
        if digits:
            return "演练只支持测试单号一二三四五六七八，请再说一次。", "reply"
        if re.search("查|运单|物流|单号|到货|到哪|运输|快递", clean):
            return "请说模拟单号，一二三四五六七八。", "reply"
        if re.search("营业|上班|几点|地址|在哪|时间|提货|取货", clean):
            return "这是离线演练，无法确认真实网点资料。您可以试试模拟查单。", "reply"
        if re.search("你好|您好|在吗|听到|喂", clean):
            return "您好，我能听到。您可以说，我想查询运单。", "reply"
        self.misses += 1
        if self.misses >= 2:
            return "暂时无法理解您的问题，我将停止演练，请使用手机接听。", "take"
        return "请再说一次，或者说，转人工。", "reply"
