"""Reviewed original inbox categories shared by the MCP service and trusted local coordinator."""

CASES = "query_service_cases"
WORK = "query_service_work_orders"
EXCEPTIONS = "query_service_exceptions"
_CATEGORIES = {
    CASES: {"ronghui": ("complaints_against", "complaints_filed", "appeals"), "yunda": ("arbitrations",)},
    WORK: {"ronghui": ("work_response", "work_processing"), "yunda": ("work_orders", "work_order_replies")},
    EXCEPTIONS: {"ronghui": ("problems", "pickups", "orders"), "yunda": ("problems", "transfers")},
}

CATEGORY_TO_TOOL = {
    platform: {key: tool for tool, platforms in _CATEGORIES.items() for key in platforms[platform]}
    for platform in ("ronghui", "yunda")
}
