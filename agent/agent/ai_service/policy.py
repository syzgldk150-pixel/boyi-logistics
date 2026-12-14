"""Closed contact and disclosure rules shared by the preview and live line."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from string import Formatter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from agent.tracking_number_validation import validate_tracking_number

LOCAL = timezone(timedelta(hours=8))
PHONE = re.compile(r"1[3-9][0-9]{9}")
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
NOTICE = "您好，这里是博益物流智能客服，本次通话将录音。"


def utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def today():
    return datetime.now(LOCAL).date()


def day_start():
    return datetime.combine(today(), datetime.min.time()) - timedelta(hours=8)


def masked(number):
    return number[:3] + "****" + number[-4:] if len(number) >= 8 else "未知号码"


def phone_number(value):
    return re.sub(r"^\+86", "", str(value or "").strip())


def bill(value):
    valid = validate_tracking_number(value)
    if not valid.ok or valid.provider not in ("ronghui", "yunda"):
        raise ValueError("请提供融辉或韵达完整单号")
    return valid.provider, valid.tracking_number


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Settings(Strict):
    incoming: bool = False
    outbound: bool = False
    sms: bool = False
    account: str = Field("", max_length=128)
    generate: list[str] = Field(default_factory=lambda: ["09:00", "14:00"], max_length=6)
    windows: list[str] = Field(default_factory=lambda: ["09:00-12:00", "14:00-18:00"], min_length=1, max_length=5)
    retain_days: int = Field(90, ge=1, le=365)
    wait_seconds: int = Field(15, ge=5, le=60)
    notify_id: str = Field("", max_length=128, pattern=r"^(ou_[a-zA-Z0-9_-]+)?$")
    limit: int = Field(50, ge=1, le=50)

    @field_validator("generate")
    @classmethod
    def check_times(cls, times):
        if any(not CLOCK.fullmatch(t) for t in times):
            raise ValueError("生成时间无效")
        return sorted(set(times))

    @field_validator("windows")
    @classmethod
    def check_windows(cls, windows):
        for value in windows:
            a, _, b = value.partition("-")
            if not (CLOCK.fullmatch(a) and CLOCK.fullmatch(b) and "08:00" <= a < b <= "20:00"):
                raise ValueError("外呼时间必须在 08:00 到 20:00 之间")
        return windows

    def allowed(self):
        current = datetime.now(LOCAL).strftime("%H:%M")
        return any(w[:5] <= current < w[6:] for w in self.windows)


class Entry(Strict):
    kind: Literal["问答", "规则", "禁止"]
    question: str = Field(min_length=1, max_length=200)
    answer: str = Field(min_length=1, max_length=400)


class Knowledge(Strict):
    address: str = Field("", max_length=120)
    hours: str = Field("", max_length=80)
    phone: str = Field("", max_length=24, pattern=r"^[0-9 -]*$")
    greeting: str = Field("请问您需要查询运单，还是咨询提货业务？", min_length=1, max_length=180)
    arrival: str = Field(
        "您的自提货物已经到达，稍后将向您发送提货地址。请问您方便什么时候过来提货？",
        min_length=1,
        max_length=240,
    )
    waiting: str = Field("正在联系工作人员，请稍候。", min_length=1, max_length=120)
    closing: str = Field("感谢您的来电，再见。", min_length=1, max_length=120)
    template: str = Field(
        "【博益物流】您的货物已到达，请前往{提货地址}提货。营业时间{营业时间}，联系电话{网点电话}。请携带相关提货凭证。",
        max_length=300,
    )
    entries: list[Entry] = Field(default_factory=list, max_length=80)

    @model_validator(mode="after")
    def check_template(self):
        fields = set()
        for _, name, fmt, conv in Formatter().parse(self.template):
            if name is not None:
                fields.add(name)
            if fmt or conv:
                raise ValueError("不支持模板格式转换")
        if fields != {"提货地址", "营业时间", "网点电话"} or not self.template.startswith("【博益物流】"):
            raise ValueError("短信须包含公司签名和三项网点信息")
        return self

    def message(self):
        if not self.address or not self.hours or not re.fullmatch(r"[0-9]{7,14}", re.sub("[ -]", "", self.phone)):
            raise ValueError("请先完善网点地址、营业时间和电话")
        content = self.template.format(提货地址=self.address, 营业时间=self.hours, 网点电话=self.phone)
        if len(content) > 300:
            raise ValueError("短信超长")
        return content


def candidates(rows, stats, details, history, blocked):
    if not isinstance(rows, list) or not stats.get("arrival_source_proof", {}).get("complete"):
        raise ValueError("R13 或到货统计缺少完整性证据")
    account = stats.get("source_account")
    if not account:
        raise ValueError("未确认本次查询使用的业务账号")
    grouped = defaultdict(list)
    seen = set()
    for row in rows:
        code = str(row.get("billNumberMain") or "").strip().upper()
        if not code or code in seen:
            raise ValueError("R13 单号重复或缺失")
        seen.add(code)
        values = details.get(code, [])
        info = values[0] if len(values) == 1 else {}
        phone = phone_number(info.get("recipient_phone"))
        name = str(info.get("recipient_name") or "").strip()
        site = str(info.get("destination_station") or "").strip()
        pcs = row.get("pcs")
        snapshots = stats["arrivals"].get(code, [])
        dates = [s.get("business_date") for s in snapshots]
        if dates and all(d and d <= today() for d in dates):
            newest = max(dates)
            latest = [s for s, d in zip(snapshots, dates) if d == newest]
        else:
            latest = []
        valid = validate_tracking_number(code)
        reason = ""
        if not valid.ok or valid.provider != "ronghui":
            reason = "运单来源或格式不符"
        elif (
            str(row.get("isSigns")) != "0"
            or row.get("signTime")
            or code in stats.get("signs", {})
            or stats.get("ledger", {}).get(code, {}).get("tms_signed")
        ):
            reason = "已签收或签收状态异常"
        elif row.get("dispatchMode") != "自提":
            reason = "非自提或送货方式不明"
        elif len(values) != 1:
            reason = "运单详情缺失或不唯一"
        elif not site or (len(latest) == 1 and latest[0].get("destination_station") != site):
            reason = "运单和到货记录的网点缺失或不一致"
        elif (
            type(pcs) is not int
            or pcs < 1
            or len(latest) != 1
            or latest[0].get("arrived_quantity") != pcs
            or latest[0].get("expected_quantity") != pcs
        ):
            reason = "未到齐或到货数量异常"
        elif not PHONE.fullmatch(phone) or not name or "*" in name:
            reason = "收件人或手机缺失、被遮挡"
        elif phone in blocked:
            reason = "已停止联系"
        elif code in history:
            reason = history[code]
        fingerprint = hashlib.sha256(json.dumps([account, name, phone, site], ensure_ascii=False).encode()).hexdigest()
        grouped[(phone, fingerprint, reason, code if reason else "")].append(code)
    identities = defaultdict(set)
    for phone, key, reason, _ in grouped:
        if PHONE.fullmatch(phone) and not reason:
            identities[phone].add(key)
    return [
        dict(
            phone=phone,
            recipient_hash=key,
            reason=reason or ("同一号码对应不同收件人或网点" if len(identities[phone]) > 1 else ""),
            bills=sorted(codes),
        )
        for (phone, key, reason, _), codes in grouped.items()
    ]
