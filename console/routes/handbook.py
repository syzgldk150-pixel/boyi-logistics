"""业务手册 module routes (robot agent layer) and the 复核请求 page that stays under 智能模型.

Access comes from ``shared.identity_routes``: the 业务手册 module grants viewing
and editing; approve, resume and retire need a super administrator. The old
``/settings/llm/handbook`` address only redirects to the module.
"""

from __future__ import annotations

import re
from typing import Any

from console.services.page_tools import Get, Post

_ENTRY = re.compile(r"/handbook/entries/([^/]+)")
_ACTION = re.compile(r"/handbook/entries/([^/]+)/([a-z]+)")
_FEE_RULE = re.compile(r"/handbook/fee-rules/([^/]+)")
_FEE_ACTION = re.compile(r"/handbook/fee-rules/([^/]+)/([a-z]+)")
_DRAFT_JOB = re.compile(r"/handbook/fee-drafts/jobs/([^/]+)")
_DRAFT_SAVE = re.compile(r"/handbook/fee-drafts/jobs/([^/]+)/save")
_DRAFT_CANCEL = re.compile(r"/handbook/fee-drafts/jobs/([^/]+)/cancel")
_SOURCE_CHECK = re.compile(r"/handbook/sources/reminders/(\d{1,18})/check")
_REVIEW = re.compile(r"/settings/llm/reviews/([^/]+)/(approve|reject)")


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/handbook":
        Get.render_handbook(app, handler)
        return True
    if path == "/settings/llm/handbook":
        app._redirect(handler, "/handbook")
        return True
    if path == "/settings/llm/reviews":
        Get.render_reviews(app, handler)
        return True
    if path == "/settings/llm/reviews/items":
        Get.reviews_list(app, handler)
        return True
    if path == "/handbook/entries":
        Get.handbook_get(app, handler, None, query)
        return True
    match = _ENTRY.fullmatch(path)
    if match:
        Get.handbook_get(app, handler, match.group(1))
        return True
    if path == "/handbook/fee-rules":
        Get.fee_rules_get(app, handler, None)
        return True
    if path == "/handbook/fee-rules/source-page":
        Get.fee_rules_source_page(app, handler, query)
        return True
    if path == "/handbook/fee-drafts/documents":
        Get.fee_drafts(app, handler, "documents")
        return True
    if path == "/handbook/fee-drafts/outline":
        Get.fee_drafts(app, handler, "outline", query=query)
        return True
    if path == "/handbook/fee-drafts/jobs":
        Get.fee_drafts(app, handler, "latest", query=query)
        return True
    match = _DRAFT_JOB.fullmatch(path)
    if match:
        Get.fee_drafts(app, handler, "job", match.group(1))
        return True
    if path == "/handbook/quote/catalog":
        Get.fee_quote(app, handler, "catalog", query)
        return True
    if path == "/handbook/quote/recent":
        Get.fee_quote(app, handler, "recent")
        return True
    if path == "/handbook/sources":
        Get.knowledge_sources(app, handler, "view", None)
        return True
    match = _FEE_RULE.fullmatch(path)
    if match:
        Get.fee_rules_get(app, handler, match.group(1))
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    if path == "/handbook/try":
        Post.handbook_try(app, handler)
        return True
    if path == "/handbook/fee-rules":
        Post.fee_rules_create(app, handler)
        return True
    if path == "/handbook/fee-rules/effective-dates":
        Post.fee_rules_effective_dates(app, handler)
        return True
    if path == "/handbook/fee-drafts/jobs":
        Post.fee_drafts(app, handler, "start")
        return True
    match = _DRAFT_SAVE.fullmatch(path)
    if match:
        Post.fee_drafts(app, handler, "save", match.group(1))
        return True
    match = _DRAFT_CANCEL.fullmatch(path)
    if match:
        Post.fee_drafts(app, handler, "cancel", match.group(1))
        return True
    if path == "/handbook/quote":
        Post.fee_quote(app, handler, "quote")
        return True
    if path == "/handbook/quote/waybill":
        Post.fee_quote(app, handler, "waybill")
        return True
    if path == "/handbook/sources/scan":
        Post.knowledge_sources(app, handler, "scan", None)
        return True
    if path == "/handbook/sources/reminders/check-all":
        Post.knowledge_sources(app, handler, "check_all", None)
        return True
    match = _SOURCE_CHECK.fullmatch(path)
    if match:
        Post.knowledge_sources(app, handler, "check", int(match.group(1)))
        return True
    if path == "/handbook/entries":
        Post.handbook_post(app, handler, None, None)
        return True
    match = _ACTION.fullmatch(path)
    if match:
        Post.handbook_post(app, handler, match.group(1), match.group(2))
        return True
    match = _FEE_ACTION.fullmatch(path)
    if match:
        Post.fee_rules_post(app, handler, match.group(1), match.group(2))
        return True
    match = _REVIEW.fullmatch(path)
    if match:
        Post.review_action(app, handler, match.group(1), match.group(2))
        return True
    return False
