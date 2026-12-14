"""Build-time only. Persist public demo prompts only. Never cache runtime user or business text."""

import hashlib
import re

from workstation.demo import GREETING
from workstation.speech import ROOT, Synthesizer


def build():
    dest = ROOT / "models/prompts"
    dest.mkdir(exist_ok=True, parents=True)
    text = (ROOT / "engine/workstation/demo.py").read_text(encoding="utf8")
    phrases = [GREETING] + re.findall('return "([^"]+)",', text)
    phrases.extend(
        [
            "您好，这里是博益物流智能客服，本次通话将录音。请问您需要查询运单，还是咨询提货业务？",
            "正在联系工作人员，请稍候。",
            "暂时未能接通工作人员，稍后我们会安排回电。再见。",
            "请告诉我完整运单号，包括开头字母。",
            "抱歉没有听清，请您再说一遍。",
            "感谢您的来电，再见。",
            "好的，已记下。请问还有什么能帮您？",
            "请一次报一个完整单号，包括开头字母。",
            "您好，这里是博益物流智能客服。请问您需要查询运单吗？",
        ]
    )
    voice = Synthesizer()
    for phrase in phrases:
        path = dest / (hashlib.sha256(phrase.encode()).hexdigest() + ".pcm")
        if not path.exists():
            data = b"".join(voice.generate(phrase))
            if len(data) <= 3200:
                raise ValueError("无效音频")
            path.write_bytes(data)


if __name__ == "__main__":
    build()
