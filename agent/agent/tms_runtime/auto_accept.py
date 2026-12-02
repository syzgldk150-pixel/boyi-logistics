"""Background auto-accept of pending pickup orders and transfers, with a Feishu notice (user 2026-12-02).

用户定（2026-12-02）：
* 融辉“订单管理”里等我方接的单（大祥、大祥S两个账号，状态“待接单”、接单网点是本网点）与韵达
  “调拨件确认”待接单的调拨件，后台发现后立即自动接单，再用常用的飞书机器人（与登录提醒同一个
  推送目标）告诉用户；
* 风火递、万邦平台订单原页接单前要先确认收费，不自动接，只推送提醒到原页手动接单；
* 韵达调拨件原页对“特殊区域/镇上自提/仓库”会提示可能有加收：照常接单，推送里带上这句提醒。

接单走与消息中心“接单”按钮相同的业务写入（``customer-service-process``：重新读取记录、按原页检查、
提交、读回核对，写入 Invocation 记录）。同一条记录在本进程只尝试一次：成功、失败或结果未知都只推送
一次，不自动重试，避免重复接单；服务重启后仍是待接单的会再尝试一次（写入前会重新读取状态）。
本模块不导入 ``feishu`` 或 ``tools``：读取、接单和推送都由组合根 ``main.py`` 注入。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 120
MAX_NOT_STARTED_PASSES = 5  # 写入没开始（系统更新中、资源忙）时下一轮再试，连续 5 轮仍没开始才提醒
READ_FAILURE_ALERT_PASSES = 3  # 连续 3 轮（约 6 分钟）读不到才提醒，偶发超时不打扰
MAX_NOTICE_ITEMS = 20
ACCEPT_OPERATION = "accept"
ACCEPT_KINDS = {"ronghui": "order", "yunda": "transfer"}
PLATFORM_LABELS = {"ronghui": "融辉代取件", "yunda": "韵达调拨件"}


@dataclass(frozen=True)
class Candidate:
    platform: str
    account_id: str
    external_id: str
    title: str
    content: str
    source_label: str
    blocked: str
    confirm: str

    @property
    def key(self) -> tuple[str, str]:
        return self.platform, self.external_id


@dataclass(frozen=True)
class Outcome:
    candidate: Candidate
    state: str  # accepted / manual / failed / not_started（写入没有开始，下一轮再试）
    message: str = ""


def candidate_from_item(platform: str, item: Mapping[str, Any]) -> Candidate | None:
    """A message-center item with an ``accept`` action of the expected kind, else None (not ours to accept)."""
    actions = item.get("actions")
    if not isinstance(actions, Mapping) or actions.get("platform") != platform:
        return None
    spec = next((spec for spec in actions.get("specs") or () if isinstance(spec, Mapping)
                 and spec.get("kind") == ACCEPT_KINDS[platform] and spec.get("operation") == ACCEPT_OPERATION), None)
    external_id = str((actions.get("item") or {}).get("external_id") or "").strip()
    account_id = str(actions.get("account_id") or "").strip()
    if spec is None or not external_id or not account_id:
        return None
    return Candidate(platform=platform, account_id=account_id, external_id=external_id,
                     title=str(item.get("title") or external_id), content=str(item.get("content") or ""),
                     source_label=str(item.get("source_label") or PLATFORM_LABELS[platform]),
                     blocked=str(spec.get("blocked") or ""), confirm=str(spec.get("confirm") or ""))


def _extra_confirm(candidate: Candidate) -> str:
    """原页接单前的额外提示（例如韵达特殊区域可能加收）；普通的“是否确认接单？”不算。"""
    text = candidate.confirm.strip()
    return "" if text in {"", "确认是否接单？", "是否确认接单？"} else text


def _describe(candidate: Candidate) -> str:
    lines = [f"· {PLATFORM_LABELS[candidate.platform]} {candidate.external_id}（{candidate.source_label}）"]
    lines += [f"  {line}" for line in candidate.content.splitlines() if line.strip()][:6]
    return "\n".join(lines)


def build_notice(outcomes: Iterable[Outcome]) -> str:
    outcomes = list(outcomes)
    sections: list[str] = []
    accepted = [o for o in outcomes if o.state == "accepted"]
    manual = [o for o in outcomes if o.state == "manual"]
    failed = [o for o in outcomes if o.state == "failed"]
    if accepted:
        sections.append(f"【自动接单】已接 {len(accepted)} 单：")
        for outcome in accepted[:MAX_NOTICE_ITEMS]:
            sections.append(_describe(outcome.candidate))
            extra = _extra_confirm(outcome.candidate)
            if extra:
                sections.append(f"  注意：{extra.removesuffix('是否确认接单？').strip()}")
    if manual:
        sections.append(f"【需要手动接单】{len(manual)} 单没有自动接：")
        for outcome in manual[:MAX_NOTICE_ITEMS]:
            sections.append(_describe(outcome.candidate))
            sections.append(f"  原因：{outcome.message}")
    if failed:
        sections.append(f"【自动接单没成功】{len(failed)} 单，请到原系统核对，不会自动重试：")
        for outcome in failed[:MAX_NOTICE_ITEMS]:
            sections.append(_describe(outcome.candidate))
            sections.append(f"  原因：{outcome.message or '原系统没有确认接单成功'}")
    hidden = sum(max(0, len(group) - MAX_NOTICE_ITEMS) for group in (accepted, manual, failed))
    if hidden:
        sections.append(f"另有 {hidden} 单未列出，请在后台消息中心查看。")
    return "\n".join(sections)


class AutoAcceptService:
    """One pass reads both sources, accepts what it may, and sends one combined notice."""

    def __init__(self, *, read_orders: Callable[[], tuple[list[Mapping[str, Any]], list[str]]],
                 read_transfers: Callable[[], list[Mapping[str, Any]]],
                 accept: Callable[[Candidate], Awaitable[Mapping[str, Any]]],
                 notify: Callable[[str], bool]):
        self._read_orders = read_orders
        self._read_transfers = read_transfers
        self._accept = accept
        self._notify = notify
        self._handled: dict[tuple[str, str], str] = {}
        self._not_started: dict[tuple[str, str], int] = {}
        self._failing_passes = 0

    async def _read(self) -> tuple[dict[str, list[Candidate]], list[str]]:
        """Candidates per platform that was read completely, plus read problems."""
        complete: dict[str, list[Candidate]] = {}
        problems: list[str] = []
        try:
            items, failures = await asyncio.to_thread(self._read_orders)
            candidates = [c for c in (candidate_from_item("ronghui", item) for item in items) if c]
            if failures:
                problems.append("融辉订单管理部分账号读取失败（" + "；".join(failures) + "）")
                complete["ronghui_partial"] = candidates
            else:
                complete["ronghui"] = candidates
        except Exception as exc:  # 读取失败只提醒，不影响韵达
            problems.append(f"融辉订单管理读取失败：{exc}")
        try:
            items = await asyncio.to_thread(self._read_transfers)
            complete["yunda"] = [c for c in (candidate_from_item("yunda", item) for item in items) if c]
        except Exception as exc:
            problems.append(f"韵达调拨件读取失败：{exc}")
        return complete, problems

    async def _handle(self, candidate: Candidate) -> Outcome:
        if candidate.blocked:
            return Outcome(candidate, "manual", candidate.blocked)
        try:
            result = await self._accept(candidate)
        except Exception as exc:
            # 业务写入接口在受理前拒绝（校验、准入）：没有执行写入。
            logger.warning("Auto-accept not started: platform=%s id=%s error=%s", candidate.platform, candidate.external_id,
                           type(exc).__name__)
            return Outcome(candidate, "not_started", str(exc) or "接单请求没有被受理")
        status = str(result.get("status") or "").upper()
        if result.get("ok") is True and status == "COMPLETED":
            return Outcome(candidate, "accepted")
        message = str(result.get("error") or result.get("error_code") or "")
        if status in {"FAILED", "CANCELLED"}:
            # Invocation 在开始执行前结束（例如系统正在更新、资源忙）：没有提交到原系统。
            return Outcome(candidate, "not_started", message)
        return Outcome(candidate, "failed", message)

    async def run_once(self) -> list[Outcome]:
        sources, problems = await self._read()
        outcomes: list[Outcome] = []
        for platform_key, candidates in sources.items():
            platform = platform_key.removesuffix("_partial")
            if platform_key == platform:
                # Only a complete read proves an old record is gone; forget it so the set stays bounded.
                current = {c.key for c in candidates}
                for store in (self._handled, self._not_started):
                    for key in [key for key in store if key[0] == platform and key not in current]:
                        del store[key]
            for candidate in candidates:
                if candidate.key in self._handled:
                    continue
                outcome = await self._handle(candidate)
                if outcome.state == "not_started":
                    tries = self._not_started.get(candidate.key, 0) + 1
                    self._not_started[candidate.key] = tries
                    if tries < MAX_NOT_STARTED_PASSES:
                        continue
                    outcome = Outcome(candidate, "failed", f"连续 {tries} 轮没能开始接单：{outcome.message}")
                self._not_started.pop(candidate.key, None)
                self._handled[candidate.key] = outcome.state
                outcomes.append(outcome)
                logger.info("Auto-accept outcome: platform=%s id=%s state=%s", candidate.platform,
                            candidate.external_id, outcome.state)
        if outcomes:
            text = build_notice(outcomes)
            if not await asyncio.to_thread(self._notify, text):
                logger.warning("Auto-accept Feishu notice was not sent: outcomes=%d", len(outcomes))
        problem = "；".join(problems)
        self._failing_passes = self._failing_passes + 1 if problem else 0
        if self._failing_passes == READ_FAILURE_ALERT_PASSES:
            # 只在连续失败到第 3 轮时提醒一次；恢复后计数清零，下次再连续失败才再提醒。
            await asyncio.to_thread(self._notify, f"【自动接单】已连续 {READ_FAILURE_ALERT_PASSES} 轮读取待接单失败，"
                                                  f"这段时间没有自动接单：{problem}")
        return outcomes

    async def run_forever(self, stop_event: asyncio.Event, interval_sec: int = INTERVAL_SECONDS) -> None:
        while not stop_event.is_set():
            try:
                await self.run_once()
            except Exception:
                logger.warning("Auto-accept pass failed", exc_info=True)
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)


__all__ = ["AutoAcceptService", "Candidate", "Outcome", "build_notice", "candidate_from_item", "INTERVAL_SECONDS"]
