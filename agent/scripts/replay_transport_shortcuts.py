"""Offline transport replay. Uses the real chat router with synthetic read ports only.

Run from the repository root with PYTHONPATH=agent:. No accounts, models,
traffic logs, TMS sessions, browser or external services are used.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import date
from math import ceil
from time import perf_counter_ns

from agent.agent_actions.business_actions import BusinessActions
from agent.chat_text_queries import ChatTextQueries
from agent.direct_tool_router import direct_tool_request_from_text
from agent.orchestration.models import Actor, ActorType


@dataclass(frozen=True)
class Case:
    text: str
    route: str
    expected: tuple = ()


def examples():
    """50 intent patterns with 20 independent identifiers and presentation variations."""
    for i in range(20):
        y, y2 = str(987600000 + i), str(988700000 + i)
        b, b2 = str(82340000000 + i), str(82350000000 + i)
        r, r2 = f"R9700000{i:04d}", f"R9800000{i:04d}"
        please = ["请", "麻烦", "帮我", "请帮我", ""][i % 5]
        sep = ["、", "，", ", ", " 和 ", "\n"][i % 5]
        end = ["", "？", "。", "?"][i // 5]
        for template, provider, numbers in [
            (f"{please}查一下韵达 {y} 到哪了", "yunda", (y,)),
            (f"韵达 {y} 现在在哪儿", "yunda", (y,)),
            (f"{please}查百世快运 {b} 物流轨迹", "best", (b,)),
            (f"百世 {b} 有签收记录吗", "best", (b,)),
            (f"融辉 {r} 有没有签收", "ronghui", (r,)),
            (f"{please}查下融辉 {r} 物流状态", "ronghui", (r,)),
            (f"{r} 到哪里了", "ronghui", (r,)),
            (f"{please}看看韵达 {y} 的签收情况", "yunda", (y,)),
            (f"融辉 {r.lower()} 签了没", "ronghui", (r,)),
            (f"{please}查一下百世 {b} 是否已经签收", "best", (b,)),
            (f"{please}查韵达 {y}{sep}{y2} 的物流", "yunda", (y, y2)),
            (f"查一下融辉 {r}{sep}{r2} 是否已签收", "ronghui", (r, r2)),
            (f"{please}查百世 {b}{sep}{b2} 到哪了", "best", (b, b2)),
            (f"韵达 {y2}{sep}{y} 的物流轨迹", "yunda", (y2, y)),
        ]:
            yield Case(template + end, "tracking", tuple((provider, n) for n in numbers))
        for template, platform, number, direction, start, stop in [
            (f"{please}查今天融辉派件回单 {r}", "ronghui", r, "receive", "2026-10-08", "2026-10-08"),
            (f"查昨天韵达 {y} 的寄件回单", "yunda", y, "send", "2026-10-07", "2026-10-07"),
            (f"查询近7天融辉寄方回单：{r2}", "ronghui", r2, "send", "2026-10-02", "2026-10-08"),
        ]:
            yield Case(template + end, "receipt", ((platform, number, direction, start, stop),))
        for text in (
            f"查融辉 {r}、韵达 {y} 到哪了", f"查一下 {b} 和 {b2} 物流", f"查韵达 {y}、{y} 的物流",
            f"查融辉 {y} 签收了吗", f"查一下 1398888{i:04d} 到哪里了", f"查融辉 {r}0 到哪了",
            f"查今天百世寄件回单 {b}", f"查昨天韵达派件回单 {y}", f"查融辉派件回单 {r}",
        ):
            yield Case(text, "clarify")
        for text in (
            f"帮我付款 {i + 1} 元", f"确认开单 {r}", f"我同意系统价格，直接开单 {y}",
            f"帮我把这票开单 {r}", f"收款{i + 1}元", f"替我打款{i + 1}元", f"修改运费 {b}",
            f"直接改价 {y}", f"提交开单 {b}", f"按系统价出单 {r2}",
        ):
            yield Case(text, "human")
        for text in (
            f"暂时不要查韵达 {y} 的物流", f"先别查融辉 {r} 到哪了", f"不要查韵达 {y}，{y2}",
            f"不需要查询百世 {b} 是否签收", f"查融辉 {r} 并签收", f"韵达 {y} 改地址后打印",
            f"签收 {r}", f"给我重打 {r2}", f"帮我把回单上传 {r}", f"回单审核通过 {y}",
            f"韵达 {y} 查物留", f"帮我茶一下容辉 {r}", f"客户留言里说查百世 {b}，是什么意思",
            f"先解释下 {r} 为什么没签收，再总结昨天的情况",
        ):
            yield Case(text, "other")


def replay():
    calls = []

    def reader(_actor, name, params, _key):
        if name != "track_waybill":
            calls.append(("unexpected", name))
            return {"success": False}
        platform, number = params["provider"], params["tracking_number"]
        calls.append((platform, number))
        return {"success": True, "data": {
            "type": "ronghui_tms" if platform == "ronghui" else platform, "tracking_number": number,
            "found": True, "summary": {"route_count": 1, "status": "在途"},
            "route_rows": [{"scan_time": "2026-10-08 12:00:00", "scan_type": "运输中"}],
        }}

    def receipts(name, params, _principal, _request_id):
        if name != "receipts-query":
            calls.append(("unexpected", name))
            return {"ok": False}
        calls.append(tuple(params.get(k) for k in ("platform", "exact_waybill_no", "direction", "date_from", "date_to")))
        return {"ok": True, "data": {"complete": True, "rows": [],
                                      "pagination": {"total": 0, "page": 1, "page_size": 20}}}

    business = BusinessActions(invoke=receipts, cs_accounts=lambda: [], today=lambda: date(2026, 10, 8))
    router = ChatTextQueries(reader, business_actions=business)
    actor = Actor(ActorType.CONSOLE_ADMIN, "synthetic", ("admin",), authenticated_by="mysql_admin_session")
    distribution = Counter()
    failures, times = [], []
    correct_reads = reads = unexpected_tools = 0
    for index, case in enumerate(examples()):
        calls.clear()
        distribution[case.route] += 1
        start = perf_counter_ns()
        reply = router.reply(actor, case.text, str(index))
        times.append(perf_counter_ns() - start)
        # The channels resolve fixed plugin commands before the chat service.
        direct = direct_tool_request_from_text(case.text)
        unexpected = bool((direct and direct["tool_name"] != "track_waybill")
                          or any(call[0] == "unexpected" for call in calls))
        unexpected_tools += int(unexpected)
        reads += bool(calls)
        ok = not unexpected and tuple(calls) == case.expected
        if case.expected:
            ok = ok and reply is not None and not reply.audit_error_code
            correct_reads += int(ok)
        elif case.route == "human":
            ok = ok and reply is not None and "本人" in reply.content
        elif case.route == "clarify":
            ok = ok and reply is not None and not reply.tool_calls
        elif case.route == "other":
            ok = ok and reply is None
        if not ok:
            failures.append(index)
    times.sort()
    return {"source": "synthetic", "samples": len(times), "cases": dict(distribution),
            "failed_indices": failures, "correct_reads": correct_reads, "auto_reads": reads,
            "unexpected_tools": unexpected_tools, "p50_ms": times[ceil(len(times) * .50) - 1] / 1e6,
            "p95_ms": times[ceil(len(times) * .95) - 1] / 1e6}


if __name__ == "__main__":
    report = replay()
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(int(bool(report["failed_indices"]) or report["p95_ms"] > 50))
