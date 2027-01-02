"""一轮工单自动响应（融辉、韵达两个插件共用同一份文件，测试核对两份完全一致）。

插件决定：回复写什么（韵达固定响应语，融辉取实例设置）、隔多久跑（后台定时）、提醒怎么写、记住哪些已经处理过；
主程序（``connector.boyi.auto_respond@1``）负责读原站、接单、按原页规则响应并读回、发飞书。

* 韵达（``RECEIVE_FIRST``）每轮先把本站待接单全部接到所选账号，再读“已接单”的工单逐张“立即响应”。
* 韵达每张工单响应核验成功后分别发飞书和微信，首次回复留给人工。融辉仍汇总发飞书。
* 原页规则拦下的（``manual``，例如外呼电话不对、已响应满 2 次）不响应，只提醒一次。
* 写入已开始却不能确认的（``failed``）提醒一次，从不重试；写入前就停下的（``not_started``，
  例如登录失效）下一轮再试，连续 ``max_not_started_passes`` 轮仍没开始才提醒。
* 每轮最多响应 ``MAX_RESPONDS_PER_RUN`` 张，多出的下一轮再响应。
* 已不在待响应的（``gone``，可能有人手动处理了）只记下，不提醒。
* 读取或接单连续失败 ``read_failure_alert_passes`` 轮才提醒一次，恢复后重新计数。
* 处理记录存在插件自己的 ``storage.kv``；每个账号都读成功时，才忘掉已不在列表里的工单。
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

CONNECTOR = "connector.boyi.auto_respond@1"
STATE_KEY = "state"
YUNDA_PROMPT = "已联系投诉人响应工单诉求"
MAX_NOTICE_ITEMS = 20
MAX_RESPONDS_PER_RUN = 50  # 与 manifest 的 respond 调用上限一致；多出的下一轮再响应
MAX_NOTICE_CHARS = 3800
DEFAULTS = {"max_not_started_passes": 5, "read_failure_alert_passes": 3}


class RespondRunError(RuntimeError):
    pass


def _code(exc):
    code = str(exc).strip()
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", code) else "AUTO_RESPOND_FAILED"


def settings(arguments, reply_max):
    values = dict(DEFAULTS)
    for key in DEFAULTS:
        value = arguments.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 20:
            raise RespondRunError("SETTINGS_INVALID")
        values[key] = value
    reply = arguments.get("reply_text")
    if not isinstance(reply, str) or not reply.strip():
        raise RespondRunError("REPLY_TEXT_MISSING")
    if len(reply.strip()) > reply_max:
        raise RespondRunError("REPLY_TEXT_TOO_LONG")
    values["reply_text"] = reply.strip()
    return values


class _Client:
    def __init__(self, broker):
        self.broker = broker
        self.refs = []
        self.write_started = False

    def _ref(self, result):
        reference = getattr(result, "host_evidence_ref", None)
        if isinstance(reference, str) and reference and len(reference) <= 512:
            self.refs.append(reference)
        return result

    def call(self, name, arguments):
        if name != "pending":
            self.write_started = True
        return self._ref(self.broker("service.invoke", action=name, role="__system__",
                                     arguments={"service": CONNECTOR, "operation": name, "arguments": arguments}))

    def load(self):
        result = self._ref(self.broker("storage.kv", action="get", role="__system__", arguments={"key": STATE_KEY}))
        value = result.get("value") if result.get("found") else None
        state = value if isinstance(value, dict) else {}
        handled = state.get("handled") if isinstance(state.get("handled"), dict) else {}
        tries = state.get("tries") if isinstance(state.get("tries"), dict) else {}
        failing = state.get("failing") if isinstance(state.get("failing"), int) else 0
        return {"handled": dict(handled), "tries": dict(tries), "failing": failing}, int(result.get("version") or 0)

    def save(self, state, version):
        self.write_started = True
        result = self._ref(self.broker("storage.kv", action="put", role="__system__",
                                       arguments={"key": STATE_KEY, "value": state, "expected_version": version}))
        return result["version"]


def _describe(label, item, *, reason=""):
    head = f"· {label} {item['title']}"
    if item.get("waybill_no"):
        head += f" 运单 {item['waybill_no']}"
    if item.get("source_label"):
        head += f"（响应前 · {item['source_label']}）"
    lines = [head, f"  工单号：{item['external_id']}"]
    if reason:
        lines.append(f"  {reason}")
    lines += [f"  {line}" for line in str(item.get("content") or "").splitlines() if line.strip()][:6]
    return "\n".join(lines)


def build_notice(label, outcomes, reply_text, received=0, read_problem=""):
    groups = {state: [] for state in ("responded", "manual", "failed", "not_started")}
    for outcome in outcomes:
        groups["not_started" if outcome.get("not_started") else outcome["state"]].append(outcome)
    sections = []
    if received:
        sections.append(f"【工单自动接单】{label}已接 {received} 张到本账号名下。")
    if groups["responded"]:
        sections.append(f"【工单已自动响应】{label} {len(groups['responded'])} 张，回复：{reply_text}")
        sections += [_describe(label, outcome["item"]) for outcome in groups["responded"][:MAX_NOTICE_ITEMS]]
    for group, title in (("manual", "需要手动响应"), ("not_started", "自动响应未开始"), ("failed", "自动响应待核实")):
        entries = groups[group]
        if not entries:
            continue
        note = "，请先核对原站处理记录，不要重发。机器人不会自动重试。" if group == "failed" else "。"
        sections.append(f"【{title}】{label} {len(entries)} 张{note}")
        for outcome in entries[:MAX_NOTICE_ITEMS]:
            sections.append(_describe(label, outcome["item"], reason=outcome["message"]))
    hidden = sum(max(0, len(group) - MAX_NOTICE_ITEMS) for group in groups.values())
    if hidden:
        sections.append(f"另有 {hidden} 张未列出，请在后台消息中心查看。")
    if read_problem:
        sections.append(read_problem)
    text = "\n".join(sections)
    return text if len(text) <= MAX_NOTICE_CHARS else text[:MAX_NOTICE_CHARS - 20] + "\n……（内容过长已截断）"


def _receive(client, accounts, problems):
    """韵达：每个账号先接单；返回接到的张数，接单出问题的写进 problems。"""
    received = 0
    for account in accounts:
        if account["system"] != "yunda":
            continue
        outcome = client.call("receive", {"slot": account["slot"]})
        if outcome["state"] == "received":
            received += int(outcome.get("received") or 0)
        else:
            problems.append(f"接单{'没开始' if outcome['state'] == 'not_started' else '没成功'}："
                            f"{outcome.get('message') or outcome['state']}")
    return received


def _after_receive(client, previous, received):
    """接单池只返回数量。列表有延迟时仅重读，不重复接单或用旧列表猜测新单。"""
    existing = {(item["slot"], item["external_id"]) for item in previous["items"]}
    for delay in (0, 1, 2):
        if delay:
            time.sleep(delay)
        pending = client.call("pending", {})
        current = {(item["slot"], item["external_id"]) for item in pending["items"]}
        if len(current - existing) >= received or any(not a["ok"] for a in pending["accounts"]):
            break
    return pending, len(current - existing)


def _yunda_notice(item):
    return ("【韵达工单已立即响应，待人工首次回复】\n"
            f"运单号：{item.get('waybill_no') or '原站未提供'}\n工单号：{item['external_id']}\n"
            f"类型：{item['title']}\n响应内容：{YUNDA_PROMPT}\n"
            f"请先向派件员核实情况，再在韵达填写预计解决时间和首次回复。\n"
            f"工单诉求：{item.get('content') or '原站未提供'}")


def run(arguments, broker, *, label, receive_first, reply_max):
    client = _Client(broker)
    counts = {"pending": 0, "received": 0, "responded": 0, "manual": 0, "failed": 0, "gone": 0,
              "retry_later": 0, "skipped": 0}
    warnings = []
    try:
        if receive_first:
            arguments = {**arguments, "reply_text": YUNDA_PROMPT}
            counts.update(feishu_sent=0, wechat_sent=0)
        options = settings(arguments, reply_max)
        state, version = client.load()
        before = repr(state)
        pending = client.call("pending", {})
        problems = []
        receipt_warning = ""
        if receive_first:
            counts["received"] = _receive(client, pending["accounts"], problems)
            if counts["received"]:
                pending, visible = _after_receive(client, pending, counts["received"])
                if any(not a["ok"] for a in pending["accounts"]):
                    receipt_warning = "接单后读取工单失败，请到韵达核对是否已立即响应。"
                elif visible < counts["received"]:
                    receipt_warning = f"接单后仅新增 {visible} 张可立即响应工单，请到韵达核对状态和权限。"
                if receipt_warning:
                    warnings.append(receipt_warning)
        accounts = pending["accounts"]
        items = pending["items"]
        counts["pending"] = len(items)
        failed_accounts = [a for a in accounts if not a["ok"]]
        if not failed_accounts:
            current = {item["external_id"] for item in items}
            for store in (state["handled"], state["tries"]):
                for key in [key for key in store if key not in current]:
                    del store[key]
        outcomes = []
        responds = 0
        for item in items:
            key = item["external_id"]
            if key in state["handled"]:
                counts["skipped"] += 1
                continue
            if responds >= MAX_RESPONDS_PER_RUN:
                counts["retry_later"] += 1
                continue
            responds += 1
            outcome = dict(client.call("respond", {
                "slot": item["slot"], "external_id": key, "bill_code": item.get("bill_code") or "",
                "work_type": item.get("work_type") or "", "work_name": item.get("work_name") or "",
                "text": options["reply_text"]}))
            if outcome["state"] == "not_started":
                tries = int(state["tries"].get(key) or 0) + 1
                state["tries"][key] = tries
                if tries < options["max_not_started_passes"]:
                    counts["retry_later"] += 1
                    continue
                outcome = {"state": "failed", "not_started": True,
                           "message": f"连续 {tries} 轮没能开始响应。{outcome['message']}"}
            state["tries"].pop(key, None)
            state["handled"][key] = outcome["state"]
            counts[outcome["state"]] += 1
            if receive_first and outcome["state"] == "responded":
                # 先记录本张响应，再发双端提醒。一个渠道失败不影响另一个，也不能重新提交响应。
                version = client.save(state, version)
                before = repr(state)
                notice = _yunda_notice(item)
                notification_error = None
                for action, counter in (("notify", "feishu_sent"), ("notify_wechat", "wechat_sent")):
                    try:
                        if client.call(action, {"text": notice}).get("sent") is True:
                            counts[counter] += 1
                    except (OSError, RuntimeError, ValueError) as exc:
                        notification_error = exc
                        warnings.append(f"{'飞书' if action == 'notify' else '微信'}提醒结果不明，工单已响应。")
                if notification_error is not None:
                    raise RespondRunError("WRITE_OUTCOME_UNKNOWN") from notification_error
            elif outcome["state"] != "gone":
                outcomes.append({**outcome, "item": item})
        problems += [a["error"] or "读取失败" for a in failed_accounts]
        state["failing"] = state["failing"] + 1 if problems else 0
        problem = ""
        if problems:
            detail = "；".join(problems)
            warnings.append(detail)
            if state["failing"] == options["read_failure_alert_passes"]:
                problem = f"【工单自动响应】{label}已连续 {state['failing']} 轮读取或接单出问题：{detail}"
        if repr(state) != before:
            client.save(state, version)  # 先记住，再提醒：提醒失败也不会重复响应或重复提醒
        deliveries = []
        if receive_first and counts["responded"]:
            deliveries.extend(counts[key] == counts["responded"] for key in ("feishu_sent", "wechat_sent"))
            if counts["feishu_sent"] < counts["responded"]:
                warnings.append("部分响应成功的工单未确认飞书送达，请检查飞书推送目标。")
            if counts["wechat_sent"] < counts["responded"]:
                warnings.append("部分响应成功的工单未确认微信送达，请检查超级管理员微信设备及会话。")
        text = build_notice(label, outcomes, options["reply_text"],
                            counts["received"] if receipt_warning or not counts["responded"] else 0,
                            "\n".join(filter(None, (receipt_warning, problem))))
        if text:
            sent = client.call("notify", {"text": text}).get("sent") is True
            if not sent:
                warnings.append("飞书提醒没有发出，请检查后台“登录提醒”的飞书推送目标。")
            deliveries.append(sent)
        notified = bool(deliveries) and all(deliveries)
        if not client.refs:
            raise RespondRunError("HOST_EVIDENCE_MISSING")
        message = (f"待响应 {counts['pending']} 张：自动响应 {counts['responded']}，需手动 {counts['manual']}，"
                   f"待核实 {counts['failed']}，已不在待响应 {counts['gone']}，下轮再试 {counts['retry_later']}"
                   + (f"；本轮接单 {counts['received']} 张" if receive_first else ""))
        if receive_first and counts["responded"]:
            message += f"；响应成功提醒：飞书 {counts['feishu_sent']} 张，微信 {counts['wechat_sent']} 张"
        if receipt_warning:
            message += "；" + receipt_warning
        data = {**counts, "notified": notified, "message": message}
        status = "FAILED" if counts["failed"] or (accounts and len(failed_accounts) == len(accounts)) else "SUCCESS"
        error = None
        if status == "FAILED":
            code = "WRITE_OUTCOME_UNKNOWN" if counts["failed"] else "SOURCE_READ_FAILED"
            error = {"code": code, "message": message if counts["failed"] else warnings[0], "retryable": False}
        return client, {
            "status": status, "data": data, "warnings": warnings, "error": error,
            "meta": {"source_system": "auto_respond", "observed_at": datetime.now(timezone.utc).isoformat(),
                     "record_count": counts["pending"], "pagination_complete": not failed_accounts,
                     "evidence_refs": client.refs},
        }
    except Exception as exc:
        code = _code(exc)
        hint = "请先在插件“设置”里填写回复内容。" if code == "REPLY_TEXT_MISSING" else ""
        return client, {
            "status": "FAILED", "data": counts, "warnings": warnings,
            "error": {"code": code, "message": hint or "工单自动响应本轮没有完成，失败原因：" + code, "retryable": False},
            "meta": {"source_system": "auto_respond", "observed_at": datetime.now(timezone.utc).isoformat(),
                     "record_count": counts["pending"], "pagination_complete": False, "evidence_refs": client.refs},
        }
