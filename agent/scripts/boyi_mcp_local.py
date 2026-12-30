"""Local-only resources. Never import from the ECS HTTP composition."""
from __future__ import annotations

import asyncio
from pathlib import Path

from agent.boyi_mcp import ToolProblem
from agent.boyi_mcp import transport
from agent.boyi_mcp.server import run_stdio
from scripts import boyi_mcp_catalog, boyi_mcp_forms, boyi_mcp_handoff, boyi_mcp_intake, boyi_mcp_page, tms_page_inventory

_DIRECTORY = Path(__file__).resolve().parents[2] / "outputs" / "boyi_mcp"
_MENU = _DIRECTORY / "pages.json"
_DRAFT = next(item for item in transport.TOOLS if item["name"] == "prepare_waybill_draft")
TOOLS = [
    *boyi_mcp_forms.TOOLS,
    boyi_mcp_intake.TOOL,
    *boyi_mcp_catalog.TOOLS,
    boyi_mcp_page.TOOL,
    {
        "name": "lookup_platform_actions",
        "description": "在本机已脱敏的原站菜单快照中查菜单路径和已见按钮。融辉 scope1 为操作场，scope2 为网点。勿自动打开或刷新融辉录入页，可能真实领号。仅供定位，不表示已授权或已实现。",
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["platform", "keyword"],
            "properties": {
                "platform": {"type": "string", "enum": ["ronghui", "yunda", "best"]},
                "scope": {"type": "string", "enum": ["scope1", "scope2"]},
                "keyword": {"type": "string", "minLength": 1, "maxLength": 32},
                "page": {"type": "integer", "minimum": 1, "maximum": 10000},
            },
        },
    },
    {
        "name": "create_local_handoff",
        "description": "在本机生成含原始客户资料的录单交接 HTML，供本人逐项复制，用完删除。"
                       "只在明确需要本地交接文件时调用，不上传、不领号、不确认价格、不正式开单。",
        "inputSchema": _DRAFT["inputSchema"],
    },
]


def _lookup(params, menu):
    term = params["keyword"].strip()
    if not term:
        raise ToolProblem("请输入菜单或控件名称。")
    try:
        if menu.resolve() != menu:
            raise ValueError
        stamp, rows = tms_page_inventory.load_evidence(menu)
    except (OSError, ValueError, RecursionError):
        raise ToolProblem("本机没有可核验的脱敏页面清单，请先完成原页清点。") from None
    matches = []
    for row in rows:
        if params.get("scope") and params["scope"] != row["scope"]:
            continue
        if row["platform"] != params["platform"] or not any(
            term in label for label in row["path"] + row["actions"]
        ):
            continue
        matches.append({
            "scope": row["scope"], "entry": row.get("entry"), "path": row["path"],
            "observed_controls": list(dict.fromkeys(row["actions"])), "complete": row.get("complete", False),
        })
    start = (params.get("page", 1) - 1) * 10
    return {
        "platform": params["platform"], "as_of": stamp.isoformat(), "executed": False,
        "evidence": "登录账号菜单快照。未见不等于没有，按钮文字不代表可调用或获准。",
        "total": len(matches), "rows": matches[start:start + 10],
    }


def execute(name, params, *, installed_menu=False):
    # The workstation may pin an older, richer capture independently of ongoing audits.
    menu = _DIRECTORY / "desktop" / "pages.json" if installed_menu else _MENU
    if name == boyi_mcp_intake.NAME:
        return boyi_mcp_intake.parse(params)
    if name in {"prepare_form_transfer", "prepare_waybill_lookup"}:
        return boyi_mcp_forms.execute(name, params)
    if name == boyi_mcp_page.NAME:
        return boyi_mcp_page.prepare(params, menu_path=menu)
    if name in boyi_mcp_catalog.NAMES:
        return boyi_mcp_catalog.execute(name, params, menu_path=menu)
    if name == "lookup_platform_actions":
        return _lookup(params, menu)
    if name == "create_local_handoff":
        try:
            path = boyi_mcp_handoff.create_sheet(params)
        except (ValueError, OSError):
            raise ToolProblem("无法生成交接单，请核对非金额资料及本机目录权限。") from None
        return {
            "status": "human_required", "executed": False, "local_file_created": True,
            "path": str(path),
            "next_step": "本人在原站核对资料和系统价格后决定是否开单。交接文件含原始资料，用完请删除。",
        }
    raise ToolProblem("没有此本地工具。")


if __name__ == "__main__":
    asyncio.run(run_stdio(local_tools=TOOLS, local_handler=execute))
