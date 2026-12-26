"""Only grounded facts reach the decision plugin. Recommendations are never grants."""
from __future__ import annotations

from datetime import datetime, timezone
import json

from agent.boyi_mcp import ToolProblem, plugin_gate
from shared.automation_project_authorization import canonical_sha256
from shared.identity_permissions import AGENT
from shared.transport_review import restrict_next

_ALLOWED = {
    "shipping": {"human_funds", "verify_funds", "human_exception", "verify_delivery", "review_receipt",
                 "first_copy", "human_print", "check_print", "track"},
    "delivery": {"inspect_delivery", "human_funds", "verify_funds", "human_exception", "await_proof", "sign", "sign_and_archive",
                 "archive", "review_receipt", "verified"},
    "service": {"human_funds", "human_exception", "acknowledge", "accept_pickup", "human_service"},
}


async def access_for(name, station, live, *, direct=False):
    """Revalidate the private identity for each operation and at handoffs."""
    from agent.boyi_mcp import extended
    access = await live.refresh_access()
    grant = station.plugins.grant
    if not (name in grant.tools and extended.DEPENDENCIES.get(name, set()) <= grant.tools
            and grant.expires > datetime.now(timezone.utc) and extended.allowed(name, access, station, live)
            and grant.person_id == access.person_id
            and (not direct or access.for_channel(AGENT).agent_level("plugins.execute") == "direct")):
        raise ToolProblem("人员、设备或插件权限已变化，已停止。")
    return access


async def decisions(bridge, rows):
    if not rows:
        return []
    if (len(rows) > 40 or not all(item["platform"] in bridge.grant.platforms for item in rows)
            or not bridge.binding(plugin_gate.PLANNING)):
        raise ToolProblem("缺少运输复核插件授权或本次清单过大。")
    args = {"packet": json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)}
    try:
        completed = await bridge.invoke(plugin_gate.PLANNING, inputs=args, timeout=25)
        if completed.get("running") or completed.get("status") != "COMPLETED":
            raise ValueError
        record = await bridge.record(plugin_gate.PLANNING, completed["invocation_id"])
        result = record["result_json"]
        data, meta = result["data"], result["meta"]
        if (record["arguments_json"] != args or record["status"] != "COMPLETED" or record.get("error_code")
                or result["status"] != "SUCCESS" or result.get("error") or meta["source_system"] != "transport"
                or meta["pagination_complete"] is not True or type(meta["record_count"]) is not int
                or meta["record_count"] != len(rows) or meta.get("write_outcome", "NOT_APPLIED") != "NOT_APPLIED"
                or data["facts_sha256"] != canonical_sha256(rows) or len(data["decisions"]) != len(rows)):
            raise ValueError
        output = []
        for index, (item, action) in enumerate(zip(rows, data["decisions"])):
            if (set(action) != {"index", "next"} or type(action["index"]) is not int
                    or action["index"] != index or action["next"] not in _ALLOWED[item["kind"]]):
                raise ValueError
            output.append(restrict_next(item["kind"], item, action["next"]))
        return output
    except ToolProblem:
        raise
    except Exception:
        raise ToolProblem("未能核实本次复核插件的建议和输入清单，请查看插件运行记录。") from None
