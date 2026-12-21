"""财务“派件账单”（邵阳大祥S站）：页面与转发。

账单由 Agent 按大祥S站已结算的“付派送费”组成。按日期查询只取首次有效到货单，按单号
查询缺到货记录时按融辉结算日计费。派送费按公斤段规则计算（配送方式为自提等的单不算），增值费与其他收入取融辉
结算明细（2026-11-26 起，不再人工选）。Console 不计算、不写库，只转发白名单字段：查询经签名
``GET /internal/v1/admin/finance/delivery-bills``，写操作先按财务写入要求核对真实后台账号、
同源请求与 ``X-Browser-Request-UUID``，再带同一请求标识转发。权限由 ``shared.identity_routes``
决定（财务可见才能查看，可操作才能确认，派送费规则与设置只允许超级管理员）。
2026-12-03 起转发“其他增值费”的录入（人工金额与原因，算进应付）。
2026-12-01 起还转发司机（只登记名字）、分给司机、司机结算单的生成/标记付款/作废（作废只允许超级管理员）。
"""

from __future__ import annotations

import re
from decimal import InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import quote

from console.app_support import current_admin_user
from console.services.delivery_draft_export import delivery_draft_xlsx
from shared.finance.delivery_bills import MAX_SPAN_DAYS, ROUNDINGS, STATION_NAME

_BASE = "/internal/v1/admin/finance/delivery-bills"
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Console path suffix -> (Agent path suffix, allowed body fields, timeout seconds, carries a request id)
_POSTS = {
    "query": ("/query", ("start", "end", "codes", "preview_driver_id", "manual_pricing"), 100, False),  # 批量上传单号后查询，只读
    "confirm": ("/confirm", ("snapshot_id", "items"), 60, True),
    "revoke": ("/revoke", ("snapshot_id", "tracking_number", "expected_revision"), 30, True),
    "assign": ("/assign", ("snapshot_id", "items", "driver_id"), 60, True),  # 分给司机（2026-12-01）
    # 其他增值费（2026-12-03）：人工录入金额与原因，确认前可改
    "extra-fee": ("/extra-fee", ("snapshot_id", "tracking_number", "fingerprint", "amount", "reason"), 30, True),
    # 刷新金额（2026-12-03）：按单号重读融辉，已确认没结算的单按最新数据重新确认
    "income-sync": ("/income-sync", ("codes",), 110, True),
    "refresh": ("/refresh", ("codes",), 110, True),
    "drivers": ("/drivers", ("name", "driver_type", "service_role"), 20, True),
    "driver-manual": ("/driver-manual", ("driver_id", "draft_id", "draft_revision", "tracking_number", "confirmed", "snapshot_id", "items",
                                         "arrival_date", "settlement_weight", "delivery_fee", "value_added_total",
                                         "extra_fee", "extra_fee_reason", "to_pay_amount"), 110, True),
    "driver-edits": ("/driver-edits", ("driver_id", "draft_id", "draft_revision", "items"), 110, True),
    "driver-claims": ("/driver-claims", ("action", "driver_id", "tracking_number", "month", "id", "revision",
                                         "amount", "note", "balance_type", "date", "basis", "checked"), 45, True),
    "driver-drafts": ("/driver-drafts", ("driver_id", "action", "draft_id", "expected_revision", "name", "items", "amount", "reason"), 60, True),
    "driver-settlements": ("/driver-settlements", ("driver_id", "items", "note", "draft_id", "draft_revision"), 60, True),
    "rules": ("/rules", ("effective_from", "segments", "rounding", "note", "driver_id", "value_added", "replace_id", "expected_revision"), 20, True),
    "rules/reprice/preview": ("/rules/reprice/preview", ("driver_id",), 60, False),
    "rules/reprice": ("/rules/reprice", ("driver_id", "preview_hash", "confirmed"), 110, True),
    "rules/trial": ("/rules/trial", ("rule", "settlement_weight"), 20, False),
    "settings": ("/settings", ("include_types", "exclude_types", "value_added_types",
                               "no_fee_methods", "expected_revision"), 20, True),
}
# 最多 5000 行，单号最多 64 字符，原因最多 200 字符（JSON 转义至多 6 字节/字符）。
# 草稿分组与整单结算只含单号、版本。按路由放宽长度，禁止将一次原子保存拆成多次请求。
_BATCH_BODY_BYTES = {"driver-edits": 8 * 1024**2, "driver-manual": 8 * 1024**2,
                     "driver-drafts": 1024**2, "driver-settlements": 1024**2}
_STATUSES = (400, 403, 404, 409, 422, 502, 503)
_ID = re.compile(r"^\d{1,18}$")


class FinanceDeliveryBillsServiceMixin:
    def _render_delivery_bills(self, handler: BaseHTTPRequestHandler) -> None:
        user = getattr(handler, "current_admin_user", None) or current_admin_user() or {}
        is_super_admin = self._is_super_admin_user(user)
        can_manage = is_super_admin or "finance:operate" in (user.get("access_permissions") or ())
        template = self.template_env.get_template("finance_delivery_bills.html")
        self._send_html(handler, template.render(
            app_title=self.settings.app_title, can_manage=can_manage, is_super_admin=is_super_admin,
            station=STATION_NAME, max_span_days=MAX_SPAN_DAYS, roundings=ROUNDINGS,
        ))

    def _render_delivery_scan(self, handler: BaseHTTPRequestHandler) -> None:
        """手机扫码分单结算（2026-12-02）：扫主单条形码，分给司机、确认并生成结算单；接口都用派件账单现有的。"""
        user = getattr(handler, "current_admin_user", None) or current_admin_user() or {}
        can_manage = self._is_super_admin_user(user) or "finance:operate" in (user.get("access_permissions") or ())
        template = self.template_env.get_template("finance_delivery_scan.html")
        self._send_html(handler, template.render(app_title=self.settings.app_title, can_manage=can_manage))

    def _delivery_reply(self, handler: BaseHTTPRequestHandler, result: dict[str, Any], fallback: str) -> None:
        if result.get("ok"):
            self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result.get("data")})
            return
        error = result.get("error")
        code = result.get("error_code") or (error.get("code") if isinstance(error, dict) else None) or "DELIVERY_BILL_FAILED"
        message = (error.get("message") if isinstance(error, dict) else error) or fallback
        status = result.get("status") if result.get("status") in _STATUSES else 502
        self._send_json(handler, status, {"ok": False, "error_code": str(code), "message": str(message)})

    def _delivery_principal(self, handler: BaseHTTPRequestHandler) -> dict[str, Any] | None:
        principal = self._mysql_console_principal()
        if principal is None:
            self._send_json(handler, HTTPStatus.FORBIDDEN, {"ok": False, "error_code": "MYSQL_ADMIN_SESSION_REQUIRED",
                                                            "message": "派件账单需要已登录的后台账号。"})
        return principal

    def _handle_delivery_bills_get(self, handler: BaseHTTPRequestHandler, action: str,
                                   query: dict[str, list[str]] | None = None, item_id: str | None = None) -> None:
        principal = self._delivery_principal(handler)
        if principal is None:
            return
        if action == "bill":
            start = str(((query or {}).get("start") or [""])[0]).strip()
            end = str(((query or {}).get("end") or [""])[0]).strip()
            if not _ISO_DATE.fullmatch(start) or not _ISO_DATE.fullmatch(end):
                self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "error_code": "INVALID_DATE",
                                                                  "message": "请选择到货表日期范围。"})
                return
            result = self._agent_request("GET", f"{_BASE}?start={start}&end={end}", timeout=100,
                                         console_principal=principal)
            self._delivery_reply(handler, result, "派件账单读取失败，请稍后重试。")
            return
        if action in {"candidates", "settlements"}:
            # 司机结算（2026-12-01）只读库：司机编号与可选的到货表日期范围原样校验后转发。
            params = {}
            for key in ("driver_id", "start", "end", "draft_id") if action == "candidates" else ("driver_id",):
                value = str(((query or {}).get(key) or [""])[0]).strip()
                if value and not (_ID.fullmatch(value) if key in {"driver_id", "draft_id"} else _ISO_DATE.fullmatch(value)):
                    self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "error_code": "INVALID_QUERY",
                                                                      "message": "查询条件无效。"})
                    return
                if value:
                    params[key] = value
            if action == "candidates" and query and "export" in query:
                # 导出参数仅供 Console 核对，不进入签名查询或任何写入路径。
                count = (query.get("item_count") or [""])[0]
                revision = (query.get("draft_revision") or [""])[0]
                if (query["export"] != ["xlsx"] or "driver_id" not in params or not _ID.fullmatch(count)
                        or any(len(values) != 1 for values in query.values())
                        or ("draft_id" in params and not _ID.fullmatch(revision))
                        or ("draft_id" not in params and "draft_revision" in query)):
                    self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "error_code": "INVALID_QUERY",
                                                                      "message": "请重新打开司机结算后导出。"})
                    return
                if "draft_id" not in params:
                    params["include_ronghui"] = "1"
            suffix = "/driver-settlements" + ("/candidates" if action == "candidates" else "")
            endpoint = suffix + ("?" + "&".join(f"{key}={value}" for key, value in params.items()) if params else "")
        elif action == "settlement":
            endpoint = f"/driver-settlements/{quote(str(item_id), safe='')}"
        elif action == "ronghui_types":
            # 派送费规则选增值费对应的融辉结算类型（2026-12-06）：Agent 每次从原站读，等得久一些。
            result = self._agent_request("GET", _BASE + "/ronghui-types", timeout=60, console_principal=principal)
            self._delivery_reply(handler, result, "融辉结算类型读取失败，可以直接输入类型名。")
            return
        else:
            endpoint = {"rules": "/rules", "settings": "/settings", "drivers": "/drivers"}[action]
        result = self._agent_request("GET", _BASE + endpoint, timeout=15, console_principal=principal)
        if action == "candidates" and query and "export" in query and result.get("ok"):
            self._export_delivery_draft(handler, result.get("data"), params, int(count), int(revision) if revision else None)
            return
        self._delivery_reply(handler, result, "派件账单设置读取失败，请稍后重试。")

    def _export_delivery_draft(self, handler, data, params, count, revision):
        try:
            changed = (data["driver"]["id"] != int(params["driver_id"])
                       or len(data["manual_pending"]) + len(data["confirmed"]) != count)
            draft = None
            if "draft_id" in params:
                draft = next((d for d in data["drafts"] if d["id"] == int(params["draft_id"])), None)
                changed = changed or not draft or draft["revision"] != revision or draft["item_count"] != count
            if changed or not count:
                message = "运单或草稿已变化，请重新打开后核对。" if changed else "没有可导出的运单。"
                self._send_json(handler, HTTPStatus.CONFLICT, {"ok": False, "error_code": "DELIVERY_DRAFT_CHANGED",
                                                               "message": message})
                return
            payload = delivery_draft_xlsx(data, draft)
        except (KeyError, TypeError, ValueError, InvalidOperation):
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "error_code": "DELIVERY_DRAFT_INVALID",
                                                              "message": "结算草稿数据不完整，请重新读取后核对。"})
            return
        filename = quote(f"司机结算草稿_{data['driver']['name']}_含融辉明细.xlsx", safe="")
        self._send_bytes(
            handler, HTTPStatus.OK, payload, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            cache_control="no-store", extra_headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )

    def _handle_delivery_bills_post(self, handler: BaseHTTPRequestHandler, action: str, item_id: str | None = None) -> None:
        if action == "rules/retire":
            agent_path, fields, timeout, with_request = f"/rules/{quote(str(item_id), safe='')}/retire", ("expected_revision",), 20, True
        elif action in {"rules/effective-date", "rules/effective-date/preview"}:
            preview = action.endswith("/preview")
            agent_path = f"/rules/{quote(str(item_id), safe='')}/effective-date" + ("/preview" if preview else "")
            fields = ("expected_revision", "effective_from") + (() if preview else ("preview_hash",))
            timeout, with_request = 30, not preview
        elif action == "rules/value-added":
            agent_path, fields, timeout, with_request = (f"/rules/{quote(str(item_id), safe='')}/value-added",
                                                         ("expected_revision", "value_added"), 20, True)
        elif action == "drivers/update":
            agent_path, fields, timeout, with_request = (f"/drivers/{quote(str(item_id), safe='')}",
                                                         ("name", "status", "driver_type", "service_role", "expected_revision"), 20, True)
        elif action in {"driver-settlements/paid", "driver-settlements/void", "driver-settlements/edit"}:
            agent_path = f"/driver-settlements/{quote(str(item_id), safe='')}/{action.rsplit('/', 1)[1]}"
            fields, timeout, with_request = ("expected_revision",), 20, True
        else:
            agent_path, fields, timeout, with_request = _POSTS[action]
        written = (self._finance_write_body(handler, max_bytes=_BATCH_BODY_BYTES[action])
                   if action in _BATCH_BODY_BYTES else self._finance_write_body(handler))
        if written is None:
            return
        body, _actor, request_id = written
        principal = self._delivery_principal(handler)
        if principal is None:
            return
        payload = {key: body[key] for key in fields if key in body}
        if with_request:
            payload["request_id"] = request_id
        result = self._agent_request("POST", _BASE + agent_path, payload=payload, timeout=timeout,
                                     console_principal=principal)
        self._delivery_reply(handler, result, "派件账单操作未完成，请刷新后核对结果。")
