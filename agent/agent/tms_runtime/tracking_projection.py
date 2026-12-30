"""Safe visible scan fields shared by account reports and single-waybill queries."""
from __future__ import annotations

import re
from typing import Any


def _require(condition):
    if not condition:
        raise ValueError("原站扫描记录格式不完整。")


# Avoid exposing descriptions, employee names, contact details, delivery addresses,
# payment fields, label drawing commands, images and upstream diagnostic text.
_STATUS = frozenset("""
收件 揽件 揽收 已揽收 已揽件 开单 已开单 装车 发件 发车 发往 发运 装包 到件 到达 已到达 卸车 中转
运输中 运输 在途 派送 派件 派件中 派送中 待派送 签收 已签收 未签收 正常签收 异常签收 拒签 签收失败
问题件 问题 留仓 分拣 分拨 退件 退回 机叉装车 机叉卸车 已作废 已取消 未审核 待客方审核 已返单 待返单
待签回 已签回 已返回 已回单 未返单 已审核 待审核 审核通过 审核拒绝 审核未通过 审核不通过 已驳回
目的分拨已发 已上传 未上传 已确认 未确认 是 否
""".split())


def visible_status(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if all(part in _STATUS or re.fullmatch("[0-9]{1,3}", part) for part in value.split("、")):
        return value
    return None


def visible_scan(row: dict) -> dict:
    _require(isinstance(row, dict))
    timestamp = row.get("scan_time") or None
    if timestamp:
        _require(isinstance(timestamp, str) and re.fullmatch(
            r"[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}[ T][0-9]{1,2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?", timestamp))
    station = row.get("scan_station")
    if (not isinstance(station, str) or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9（）()· -]{1,48}", station)
            or re.search("[0-9]{5}", station)
            or not station.endswith(("站", "点", "场", "部", "中心", "公司", "分拨", "仓", "仓库", "网格"))):
        station = None
    return {"time": timestamp, "station": station, "status": visible_status(row.get("scan_type") or row.get("status"))}
