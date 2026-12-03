"""一轮自动接单（融辉订单、韵达调拨件两个插件共用同一份文件，测试核对两份完全一致）。

插件决定：哪些单接、哪些只提醒、隔多久跑（后台定时）、提醒怎么写、记住哪些已经处理过；
主程序（``connector.boyi.auto_accept@1``）负责读原站、按原页规则接单并读回、发飞书。

* 原页规则拦下的（``blocked``，例如风火递、万邦要先确认收费）不接，只提醒一次。
* 接单写入已开始却不能确认的（``failed``）提醒一次，从不重试；写入前就停下的（``not_started``，
  例如登录失效）下一轮再试，连续 ``max_not_started_passes`` 轮仍没开始才提醒。
* 已不在待接单的（``gone``，可能有人手动接了）只记下，不提醒。
* 账号读取失败连续 ``read_failure_alert_passes`` 轮才提醒一次，恢复后重新计数。
* 处理记录存在插件自己的 ``storage.kv``（主程序按实例保存，重启、换实例不丢）；
  每个账号都读成功时，才忘掉已不在列表里的单，记录不会无限增长。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

CONNECTOR = "connector.boyi.auto_accept@1"
STATE_KEY = "state"
MAX_NOTICE_ITEMS = 20
MAX_NOTICE_CHARS = 3800
DEFAULTS = {"max_not_started_passes": 5, "read_failure_alert_passes": 3}
_GENERIC_CONFIRM = {"", "确认是否接单？", "是否确认接单？"}


class AcceptRunError(RuntimeError):
    pass


def _code(exc):
    code = str(exc).strip()
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", code) else "AUTO_ACCEPT_FAILED"


def settings(arguments):
    values = dict(DEFAULTS)
    for key in DEFAULTS:
        value = arguments.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 20:
            raise AcceptRunError("SETTINGS_INVALID")
        values[key] = value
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
        self._ref(self.broker("storage.kv", action="put", role="__system__",
                              arguments={"key": STATE_KEY, "value": state, "expected_version": version}))


def _extra_confirm(item):
    """原页接单前的额外提示（例如韵达特殊区域可能加收）；普通的“是否确认接单？”不算。"""
    text = str(item.get("confirm") or "").strip()
    return "" if text in _GENERIC_CONFIRM else text.removesuffix("是否确认接单？").strip()


def _describe(label, item):
    lines = [f"· {label} {item['external_id']}" + (f"（{item['source_label']}）" if item.get("source_label") else "")]
    lines += [f"  {line}" for line in str(item.get("content") or "").splitlines() if line.strip()][:6]
    return "\n".join(lines)


def build_notice(label, outcomes, read_problem=""):
    groups = {state: [o for o in outcomes if o["state"] == state] for state in ("accepted", "manual", "failed")}
    sections = []
    if groups["accepted"]:
        sections.append(f"【自动接单】{label}已接 {len(groups['accepted'])} 单：")
        for outcome in groups["accepted"][:MAX_NOTICE_ITEMS]:
            sections.append(_describe(label, outcome["item"]))
            extra = _extra_confirm(outcome["item"])
            if extra:
                sections.append(f"  注意：{extra}")
    if groups["manual"]:
        sections.append(f"【需要手动接单】{label} {len(groups['manual'])} 单没有自动接：")
        for outcome in groups["manual"][:MAX_NOTICE_ITEMS]:
            sections.append(_describe(label, outcome["item"]))
            sections.append(f"  原因：{outcome['message']}")
    if groups["failed"]:
        sections.append(f"【自动接单没成功】{label} {len(groups['failed'])} 单，请到原系统核对，不会自动重试：")
        for outcome in groups["failed"][:MAX_NOTICE_ITEMS]:
            sections.append(_describe(label, outcome["item"]))
            sections.append(f"  原因：{outcome['message'] or '原系统没有确认接单成功'}")
    hidden = sum(max(0, len(group) - MAX_NOTICE_ITEMS) for group in groups.values())
    if hidden:
        sections.append(f"另有 {hidden} 单未列出，请在后台消息中心查看。")
    if read_problem:
        sections.append(read_problem)
    text = "\n".join(sections)
    return text if len(text) <= MAX_NOTICE_CHARS else text[:MAX_NOTICE_CHARS - 20] + "\n……（内容过长已截断）"


def run(arguments, broker, *, label):
    client = _Client(broker)
    counts = {"pending": 0, "accepted": 0, "manual": 0, "failed": 0, "gone": 0, "retry_later": 0, "skipped": 0}
    warnings = []
    try:
        options = settings(arguments)
        state, version = client.load()
        before = repr(state)
        pending = client.call("pending", {})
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
        for item in items:
            key = item["external_id"]
            if key in state["handled"]:
                counts["skipped"] += 1
                continue
            if item["blocked"]:
                outcome = {"state": "manual", "message": item["blocked"]}
            else:
                outcome = dict(client.call("accept", {"slot": item["slot"], "external_id": key}))
            if outcome["state"] == "not_started":
                tries = int(state["tries"].get(key) or 0) + 1
                state["tries"][key] = tries
                if tries < options["max_not_started_passes"]:
                    counts["retry_later"] += 1
                    continue
                outcome = {"state": "failed", "message": f"连续 {tries} 轮没能开始接单：{outcome['message']}"}
            state["tries"].pop(key, None)
            state["handled"][key] = outcome["state"]
            counts[outcome["state"]] += 1
            if outcome["state"] != "gone":
                outcomes.append({**outcome, "item": item})
        state["failing"] = state["failing"] + 1 if failed_accounts else 0
        problem = ""
        if failed_accounts:
            detail = "；".join(a["error"] or "读取失败" for a in failed_accounts)
            warnings.append(f"{len(failed_accounts)} 个账号读取失败：{detail}")
            if state["failing"] == options["read_failure_alert_passes"]:
                problem = (f"【自动接单】{label}已连续 {state['failing']} 轮读取待接单失败，"
                           f"这段时间没有自动接单：{detail}")
        if repr(state) != before:
            client.save(state, version)  # 先记住，再提醒：提醒失败也不会重复接单或重复提醒
        text = build_notice(label, outcomes, problem)
        notified = False
        if text:
            notified = client.call("notify", {"text": text}).get("sent") is True
            if not notified:
                warnings.append("飞书提醒没有发出，请检查后台“登录提醒”的飞书推送目标。")
        if not client.refs:
            raise AcceptRunError("HOST_EVIDENCE_MISSING")
        message = (f"待接单 {counts['pending']} 单：自动接单 {counts['accepted']}，需手动 {counts['manual']}，"
                   f"未成功 {counts['failed']}，已不在待接单 {counts['gone']}，下轮再试 {counts['retry_later']}")
        data = {**counts, "notified": notified, "message": message}
        status = "FAILED" if counts["failed"] or (accounts and len(failed_accounts) == len(accounts)) else "SUCCESS"
        error = None
        if status == "FAILED":
            code = "WRITE_OUTCOME_UNKNOWN" if counts["failed"] else "SOURCE_READ_FAILED"
            error = {"code": code, "message": message if counts["failed"] else warnings[0], "retryable": False}
        return client, {
            "status": status, "data": data, "warnings": warnings, "error": error,
            "meta": {"source_system": "auto_accept", "observed_at": datetime.now(timezone.utc).isoformat(),
                     "record_count": counts["pending"], "pagination_complete": not failed_accounts,
                     "evidence_refs": client.refs},
        }
    except Exception as exc:
        code = _code(exc)
        return client, {
            "status": "FAILED", "data": counts, "warnings": warnings,
            "error": {"code": code, "message": "自动接单本轮没有完成，失败原因：" + code, "retryable": False},
            "meta": {"source_system": "auto_accept", "observed_at": datetime.now(timezone.utc).isoformat(),
                     "record_count": counts["pending"], "pagination_complete": False, "evidence_refs": client.refs},
        }
