"""Pure parsing, validation, and formatting helpers for Feishu previews."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from agent.feishu_command_contract import is_scan_cancel_text, is_scan_confirm_text
from agent.orchestration.models import OrchestrationError
from agent.orchestration.scan_preview_binding import normalize_preview_invocation_id
from feishu.automation_messages import automation_result_reply
from shared.automation_preview_contract import PREVIEW_CONTRACT_VERSION, valid_preview_state, selection_limit


SELECTION_PREVIEW_PENDING_TTL = 900
SCAN_PREVIEW_PENDING_TTL = 900
FEISHU_SAFE_TEXT_BYTES = 3500

SCAN_PREVIEW_ERROR_MESSAGES = {
    "SCAN_PREVIEW_ID_INVALID": "扫描预览标识无效，请重新发送“扫描”。",
    "SCAN_PREVIEW_NOT_FOUND": "扫描预览不存在，请重新发送“扫描”。",
    "SCAN_PREVIEW_INCOMPLETE": "扫描预览尚未完整生成，请重新发送“扫描”。",
    "SCAN_PREVIEW_INVALID": "扫描预览证据无效，请重新发送“扫描”。",
    "SCAN_PREVIEW_EXPIRED": "扫描预览已超过十五分钟，请重新发送“扫描”。",
    "SCAN_PREVIEW_STALE": "扫描数据已变化，请重新发送“扫描”后再确认。",
    "PROJECT_INVOCATION_STALE": "扫描项目配置已变化，请重新发送“扫描”。",
    "SCAN_PREVIEW_ALREADY_CONSUMED": "该预览已提交过正式请求，请在自动化页面查看本次执行记录。",
    "REQUEST_ID_REUSED": "本次飞书事件标识已被使用，请重新发送“确认”。",
    "SCAN_PREVIEW_FORMAL_EXECUTION_DISABLED": "正式扫描尚未开放，本次没有写入第三方系统。",
    "SCAN_PREVIEW_CONTEXT_REQUIRED": "服务端扫描合同缺少预览上下文，正式执行已阻断。",
    "SCAN_PREVIEW_CONTEXT_INVALID": "服务端扫描合同与预览不一致，正式执行已阻断。",
}

def split_text_chunks(
    lines: list[str],
    *,
    max_bytes: int = FEISHU_SAFE_TEXT_BYTES,
) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_bytes = 0
    for raw_line in lines:
        line = str(raw_line)
        line_bytes = len(line.encode("utf-8"))
        if line_bytes > max_bytes:
            raise ValueError("单行分批消息超过飞书安全长度")
        separator_bytes = 1 if current else 0
        if current and current_bytes + separator_bytes + line_bytes > max_bytes:
            chunks.append("\n".join(current))
            current = []
            current_bytes = 0
            separator_bytes = 0
        current.append(line)
        current_bytes += separator_bytes + line_bytes
    if current:
        chunks.append("\n".join(current))
    return chunks


def parse_split_selection(text: str, candidate_count: int) -> list[int]:
    normalized = str(text or "").strip()
    if candidate_count <= 0:
        raise ValueError("当前没有可选择的运单")
    if normalized == "全部":
        return list(range(1, candidate_count + 1))
    for separator in ("，", "、"):
        normalized = normalized.replace(separator, ",")
    if (
        not normalized
        or normalized.startswith(",")
        or normalized.endswith(",")
        or ",," in normalized
    ):
        raise ValueError("请输入数字、逗号分隔数字、区间或“全部”")
    selected: list[int] = []
    seen: set[int] = set()
    for raw_token in normalized.split(","):
        token = raw_token.strip()
        if re.fullmatch(r"\d+", token):
            values = [int(token)]
        else:
            match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", token)
            if not match:
                raise ValueError(f"非法序号：{token or '空'}")
            start = int(match.group(1))
            end = int(match.group(2))
            if start > end:
                raise ValueError(f"区间起始序号不能大于结束序号：{token}")
            values = list(range(start, end + 1))
        for value in values:
            if value < 1 or value > candidate_count:
                raise ValueError(f"序号越界：{value}（可选 1-{candidate_count}）")
            if value in seen:
                raise ValueError(f"序号重复或区间重叠：{value}")
            seen.add(value)
            selected.append(value)
    if not selected:
        raise ValueError("至少选择一个序号")
    return selected


def split_candidate_lines(
    candidates: list[dict[str, Any]],
    hidden_completed: int,
    *, maximum: int,
) -> list[str]:
    lines = [
        f"待执行分批运单 {len(candidates)} 单（已隐藏完整成功 {hidden_completed} 单）：",
    ]
    for index, item in enumerate(candidates, start=1):
        lines.append(
            f"{index}. {item.get('bill_code')} "
            f"[{item.get('problem_item_status') or item.get('status') or '未执行'}] "
            f"{item.get('problem_type')}，已到{item.get('arrived_quantity')}/"
            f"应到{item.get('expected_quantity')}件"
        )
    lines.extend(
        [
            "",
            f"每次最多选择 {maximum} 单；" + ("回复“确认”直接执行全部；" if len(candidates) <= maximum else "候选超过上限，请先选择部分运单；") + "输入序号：2 / 1,3,5 / 2-4。",
            "回复“取消”放弃；部分选择后需再次回复“确认”执行；15 分钟内有效。",
        ]
    )
    return lines


def split_selected_lines(selected: list[dict[str, Any]]) -> list[str]:
    lines = [f"已选择 {len(selected)} 单："]
    for item in selected:
        lines.append(
            f"- {item.get('bill_code')} "
            f"[{item.get('problem_item_status') or item.get('status') or '未执行'}] "
            f"{item.get('problem_type')}"
        )
    lines.extend(["", "回复“确认”正式执行，回复“取消”放弃。15 分钟内有效。"])
    return lines


def selection_preview_ttl(projection: dict[str, Any]) -> int:
    expires_at = datetime.fromisoformat(
        str(projection["expires_at"]).replace("Z", "+00:00")
    )
    remaining = int((expires_at - datetime.now(timezone.utc)).total_seconds())
    return max(1, min(SELECTION_PREVIEW_PENDING_TTL, remaining))


def selection_confirmation_ttl(pending: dict[str, Any]) -> int:
    try:
        expires_at = datetime.fromisoformat(
            str(pending.get("expires_at") or "").replace("Z", "+00:00")
        )
    except ValueError:
        return 0
    if expires_at.tzinfo is None:
        return 0
    remaining = int((expires_at - datetime.now(timezone.utc)).total_seconds())
    return max(0, min(SELECTION_PREVIEW_PENDING_TTL, remaining))


def normalize_selection_preview_projection(
    value: Any,
    *,
    expected_automation_id: str,
    expected_invocation_id: str,
) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    try:
        preview_invocation_id = normalize_preview_invocation_id(value.get("preview_invocation_id"))
        invocation_id = normalize_preview_invocation_id(expected_invocation_id)
        expires_at = datetime.fromisoformat(
            str(value.get("expires_at") or "").replace("Z", "+00:00")
        )
        observed_at = datetime.fromisoformat(
            str(value.get("observed_at") or "").replace("Z", "+00:00")
        )
    except (OrchestrationError, ValueError):
        return None
    raw_count = value.get("candidate_count")
    raw_candidates = value.get("candidates")
    if (
        value.get("contract_version") != PREVIEW_CONTRACT_VERSION
        or str(value.get("automation_id") or "") != expected_automation_id
        or preview_invocation_id != invocation_id
        or expires_at.tzinfo is None
        or observed_at.tzinfo is None
        or expires_at <= observed_at
        or type(raw_count) is not int
        or not isinstance(raw_candidates, list)
        or raw_count != len(raw_candidates)
        or not isinstance(value.get("summary"), dict)
        or not valid_preview_state(value)
    ):
        return None
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_candidate in raw_candidates:
        if not isinstance(raw_candidate, dict):
            return None
        bill_code = str(raw_candidate.get("bill_code") or "").strip()
        if not bill_code or len(bill_code) > 128 or bill_code in seen:
            return None
        seen.add(bill_code)
        candidate = dict(raw_candidate)
        candidate["bill_code"] = bill_code
        candidates.append(candidate)
    if "selection_limit" in value:
        try:
            selection_limit(value["selection_limit"])
        except ValueError:
            return None
    projection = dict(value)
    projection["preview_invocation_id"] = preview_invocation_id
    projection["candidates"] = candidates
    return projection


def self_pickup_candidate_lines(
    candidates: list[dict[str, Any]],
    duplicate_source_rows: int,
    *, maximum: int,
) -> list[str]:
    lines = [f"待上传自提到货问题件候选 {len(candidates)} 单："]
    for item in candidates:
        lines.append(f"- {item.get('bill_code')}")
    if duplicate_source_rows:
        lines.append(f"来源表重复行：{duplicate_source_rows} 行（已合并）")
    lines.append("")
    if not candidates:
        lines.append("当前没有需要上传的候选数据。")
    elif len(candidates) > maximum:
        lines.append(
            f"候选超过单次上限 {maximum} 单，本次未开放确认入口。"
        )
    else:
        lines.append("回复“确认”上传全部候选，回复“取消”放弃；15 分钟内有效。")
    return lines


_SELF_PICKUP_LABELS = {
    "uploaded": ("新上传", "已上传并核实"),
    "skipped": ("跳过", "已登记，已跳过"),
    "unknown": ("待核实", "结果待核实"),
    "failed": ("失败", "处理失败"),
    "not_attempted": ("未执行", "未执行"),
}


def self_pickup_formal_replies(result: dict[str, Any], selected: list[str]) -> tuple[list[str], str] | None:
    """Report only host-confirmed outcomes for the exact selection in this request."""
    payload = result.get("result")
    data = payload.get("data") if isinstance(payload, dict) else result.get("output")
    if not isinstance(data, dict) or "item_results" not in data:
        return None  # Preserve the normal task message for older results and pre-execution errors.
    rows = data["item_results"]
    status = result.get("status")
    invalid = (["自提到货问题件逐单结果无法核对，请查看本次执行记录，避免重复提交。"],
               "self_pickup_result_invalid")
    if (
        not isinstance(rows, list) or not isinstance(selected, list) or not selected or len(rows) != len(selected)
        or any(not isinstance(bill, str) or not re.fullmatch(r"\S{1,128}", bill) for bill in selected)
        or len(set(selected)) != len(selected)
        or status not in {"COMPLETED", "FAILED", "WRITE_OUTCOME_UNKNOWN", "CANCELLED"}
    ):
        return invalid
    counts: Counter[str] = Counter()
    details = []
    for bill, row in zip(selected, rows):
        if not isinstance(row, dict) or row.get("bill_code") != bill:
            return invalid
        state = row.get("status")
        if not isinstance(state, str) or state not in _SELF_PICKUP_LABELS:
            return invalid
        counts[state] += 1
        details.append(f"{bill}｜{_SELF_PICKUP_LABELS[state][1]}")
    if status == "COMPLETED" and (result.get("error_code") or counts["uploaded"] + counts["skipped"] != len(selected)):
        return invalid
    summary = "，".join(f"{label} {counts[key]} 单" for key, (label, _) in _SELF_PICKUP_LABELS.items() if counts[key])
    lines = [f"自提到货问题件共 {len(selected)} 单，{summary}。", *details]
    if counts["unknown"] or status == "WRITE_OUTCOME_UNKNOWN" or result.get("error_code") == "WRITE_OUTCOME_UNKNOWN":
        lines.append("请核对融辉登记问题件和本次执行记录，避免重复提交。")
        kind = "automation_project_write_outcome_unknown"
    elif status == "COMPLETED":
        kind = "automation_project_completed"
    elif status == "CANCELLED":
        lines.append("本次任务已取消。")
        kind = "automation_project_cancelled"
    else:
        lines.append("本次任务未完成，请在自动化页面查看执行记录。")
        kind = "automation_project_failed"
    return split_text_chunks(lines), kind


def contains_account_override(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            _account_field_name(key) or contains_account_override(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(contains_account_override(item) for item in value)
    return False


def _account_field_name(value: Any) -> bool:
    field_name = str(value or "").strip().lower()
    return (
        field_name in {"account_id", "account_ids"}
        or field_name.endswith(("_account_id", "_account_ids"))
    )


def scan_preview_error_message(error_code: Any) -> str:
    code = str(error_code or "").strip()
    return SCAN_PREVIEW_ERROR_MESSAGES.get(
        code,
        "扫描结果暂时无法确认，请在自动化页面核对本次执行记录，避免重复提交。",
    )


def scan_formal_replies(result: dict[str, Any]) -> tuple[list[str], str]:
    """Report only this invocation's verified counts and individual station exceptions."""
    code = str(result.get("error_code") or "").strip()
    if result.get("status") == "WRITE_OUTCOME_UNKNOWN" or code == "WRITE_OUTCOME_UNKNOWN":
        return [
            "正式扫描已停止，可能已有部分写入，尚未核实最终结果。"
            "请在自动化页面查看本次执行记录，并核对融辉发件扫描记录，避免重复提交。"
        ], "automation_project_write_outcome_unknown"
    if code in SCAN_PREVIEW_ERROR_MESSAGES:
        return [scan_preview_error_message(code)], f"scan_preview_formal_error:{code}"
    payload = result.get("result")
    data = payload.get("data") if isinstance(payload, dict) else result.get("output")
    if result.get("status") != "COMPLETED" or not isinstance(data, dict) or "station_errors" not in data:
        if code and result.get("status") == "COMPLETED":
            return [scan_preview_error_message(code)], "scan_preview_confirmation_unknown"
        text, kind = automation_result_reply(task_name="正式扫描", result=result)
        return [text], kind
    errors = data["station_errors"]
    counts = [data.get(key) for key in (
        "scheduled_items", "scanned", "skipped_signed_count", "station_error_count", "omitted_items"
    )]
    scheduled, scanned, skipped, failed, omitted = counts
    if (
        code or any(type(value) is not int or value < 0 for value in counts)
        or not isinstance(errors, list) or len(errors) != failed
        or scheduled != scanned + skipped + failed
        or any(
            not isinstance(row, dict) or any(
                not isinstance(row.get(key), str) or not row[key].strip() or len(row[key]) > limit
                for key, limit in (("bill_code", 128), ("station_name", 256), ("reason", 128))
            ) for row in errors
        )
        or len({row["bill_code"] for row in errors}) != failed
    ):
        return [scan_preview_error_message("")], "scan_preview_confirmation_unknown"
    title = "正式扫描已结束" if failed or omitted else "正式扫描已完成"
    lines = [f"{title}，已扫描并核实 {scanned} 件。", f"已签收或今日已扫跳过 {skipped} 件，异常跳过 {failed} 件。"]
    if omitted:
        lines.append(f"另有 {omitted} 件未排入本次扫描。")
    if errors:
        lines.append("以下子单未做发件扫描，请核实是否错到。")
        for row in errors:
            bill, station, reason = (" ".join(row[key].split()) for key in ("bill_code", "station_name", "reason"))
            lines.append(f"{bill}｜{station}｜{reason}")
    return split_text_chunks(lines), "scan_formal_with_exceptions" if failed else "automation_project_completed"


def scan_preview_ttl(projection: dict[str, Any]) -> int:
    expires_at = datetime.fromisoformat(
        str(projection["expires_at"]).replace("Z", "+00:00")
    )
    remaining = int((expires_at - datetime.now(timezone.utc)).total_seconds())
    return max(1, min(SCAN_PREVIEW_PENDING_TTL, remaining))


def scan_confirmation_ttl(pending: dict[str, Any]) -> int:
    try:
        expires_at = datetime.fromisoformat(
            str(pending.get("expires_at") or "").replace("Z", "+00:00")
        )
    except ValueError:
        return 0
    if expires_at.tzinfo is None:
        return 0
    remaining = int((expires_at - datetime.now(timezone.utc)).total_seconds())
    return max(0, min(SCAN_PREVIEW_PENDING_TTL, remaining))


def scan_preview_reply(projection: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"扫描日期：{projection['target_date']}",
            f"扫描件数：{projection['selection_count']}",
            "",
            "回复“确认”开始扫描，回复“取消”放弃。",
        ]
    )
