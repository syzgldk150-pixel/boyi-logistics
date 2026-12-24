"""Bind a local menu entry to a passive comparison on an already open Chrome tab."""
from __future__ import annotations

import time

from agent.boyi_mcp import ToolProblem
from scripts import boyi_mcp_catalog as catalog
from scripts import boyi_mcp_forms as forms
from scripts import tms_page_inventory as inventory

NAME = "prepare_page_inspection"
TOOL = {"name": NAME, "description": (
    "生成仅供 Chrome DevTools 在已打开原页比对控件的只读检查。按平台、匿名菜单范围及唯一入口编号选取快照。"
    "不打开页面，不查询业务，不检查实际账号权限，不返回输入值，不点击。勿自动打开或刷新融辉录入页。"
), "inputSchema": {"type": "object", "additionalProperties": False,
                    "properties": {**catalog._CONTEXT, "entry_id": catalog._ID},
                    "required": [*catalog._CONTEXT, "entry_id"]}}
_STATES = {"present", "missing", "ambiguous", "disabled"}


def prepare(params, *, menu_path=None):
    row = catalog.resolve_entry(params, menu_path=menu_path)
    context = "/".join(row["path"])
    leaf = row["path"][-1]
    _, entries = catalog._load(params, menu_path)
    # Duplicate titles cannot be distinguished by a visible tab. Never infer the user's account from a title.
    if (row.get("entry") or entries.get(params["entry_id"]) != row
            or sum(entry["path"][-1] == leaf for entry in entries.values()) != 1
            or inventory.FUNDS.search(context) or catalog._FINANCE.search(context) or catalog._SECURITY.search(context)
            or not row["actions"] or len(row["actions"]) > 60):
        raise ToolProblem("入口存在歧义、没有可对照的控件或属于敏感页面，无法进行该项核验。")
    markers = list(dict.fromkeys(row["actions"]))
    payload = {"platform": params["platform"], "title": leaf, "labels": markers,
               "expires": int(time.time() + forms._LIMIT) * 1000}
    return {"status": "prepared", "executed": False, "expires_ms": payload["expires"],
            "entry_id": params["entry_id"], "labels": markers, "platform": params["platform"],
            "next_step": "仅在指定的已打开原页交给受信任客户端。比对结果不证明账号、权限或整页完整性。",
            "_form_transfer": {"function": forms._render("boyi_mcp_page.js", payload)}}


def project(parsed, expected):
    if parsed.get("submitted") is not False or parsed.get("retry_allowed") is not False:
        raise ValueError
    common = {"submitted": False, "retry_allowed": False, "account_verified": False, "complete": False}
    if parsed.get("status") == "blocked":
        return {**common, "status": "blocked"}
    comparisons = parsed.get("comparisons")
    if (parsed.get("platform") != expected["platform"] or parsed.get("status") != "compared"
            or not isinstance(comparisons, list) or len(comparisons) != len(expected["labels"])
            or not all(isinstance(value, str) and value in _STATES for value in comparisons)):
        raise ValueError
    return {**common, "status": "compared", "entry_id": expected["entry_id"],
            "controls": [{"label": label, "observed": state}
                         for label, state in zip(expected["labels"], comparisons, strict=True)]}
