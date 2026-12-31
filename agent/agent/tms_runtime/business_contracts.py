"""Closed business inputs and result verification shared by direct APIs and CLI tools."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

# 各平台原页回读的审核状态码：融辉 AUDIT_STATUS，韵达寄件回单 Audit_Status。
RECEIPT_AUDIT_STATUS_CODES = {
    "ronghui": {"passed": "2", "passed_no_return": "2", "failed": "3"},
    "yunda": {"passed": "1", "failed": "2"},
}


class GovernedAdapterError(ValueError):
    """Raised when a narrow adapter receives an internally inconsistent input."""


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _valid_observed_at(value: Any) -> bool:
    text = _clean(value)
    if not text:
        return False
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _selected(source: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: source[name] for name in names if name in source}


def build_receipts_sync_params(params: dict[str, Any]) -> dict[str, Any]:
    return _selected(
        params,
        (
            "platform",
            "direction",
            "date_from",
            "date_to",
            "q",
            "receipt_status",
            "date_type",
            "code_type",
            "page_size",
            "max_pages",
            "timeout_sec",
            "source_workers",
        ),
    )


def build_receipts_audit_params(params: dict[str, Any]) -> dict[str, Any]:
    return _selected(
        params,
        (
            "receipt_id",
            "platform",
            "direction",
            "result",
            "reason",
            "waybill_no",
            "receipt_no",
            "return_waybill_no",
        ),
    )


def build_clock_in_params(params: dict[str, Any]) -> dict[str, Any]:
    selected = _selected(
        params,
        (
            "account_id",
            "sitecode",
            "sitefbcode",
            "sitename",
            "sitefbname",
            "first_type",
            "second_type",
            "delay_seconds",
        ),
    )
    selected["mode"] = "api"
    # Keep the legacy server-side timeout envelope.  The outer governed tool
    # has a larger timeout so cancellation and final evidence can still be
    # recorded cleanly.
    return {"params": selected, "timeout_sec": 60, "client_timeout_sec": 75}


def _customer_base(params: dict[str, Any], action: str) -> dict[str, Any]:
    result = {
        "platform": params["platform"],
        "account_id": params["account_id"],
        "action": action,
    }
    account_label = _clean(params.get("account_label"))
    if account_label:
        result["account_label"] = account_label
    return result


def build_customer_action_params(action: str, params: dict[str, Any]) -> dict[str, Any]:
    """Build the runtime payload for one fixed customer-service action."""

    result = _customer_base(params, action)
    if action == "query":
        filters = _selected(
            params,
            ("direction", "q", "waybill_no", "date_from", "date_to", "page", "rows", "page_size"),
        )
        if "current_site_only" in params:
            if (params["current_site_only"] is not True or params["platform"] != "ronghui"
                    or not params.get("waybill_no") or params.get("q") or not params.get("date_from")
                    or not params.get("date_to") or params["direction"] not in ("published_to_me", "my_published")):
                raise GovernedAdapterError("本站问题件查询需要融辉账号、单号、方向和起止日期。")
            filters["current_site_only"] = True
        result["direction"] = params["direction"]
        result["filters"] = filters
        return result

    if action == "fetch_attachment":
        result["payload"] = {"source_url": params["source_url"]}
        return result

    if action in {"detail", "mark_read", "reply"}:
        item = _selected(params, ("external_id", "source_direction", "waybill_no", "status", "registered_at"))
        result["item"] = item
        if action == "detail":
            return result
        if action == "mark_read":
            # Ronghui intentionally remains capture-required until the real
            # update fields are known.  This adapter never accepts arbitrary
            # update_fields from callers.
            result["payload"] = {}
            return result
        # 原页回复表单的全部字段（2026-11-27 按原页重做，规则在 shared/problem_reply_rules.py）。
        result["payload"] = _selected(params, ("reply_text", "prob_status", "old_prob_status", "review_entry_status", "pick_type", "pickup_day",
                      "pickup_hour", "return_opinion", "drivers", "attachments"))
        return result

    if action == "publish":
        payload = dict(params["payload"])
        platform = _clean(params["platform"]).lower()
        payload_fields = set(payload)
        ronghui_fields = {
            "bill_code",
            "problem_type",
            "owner_problem_type",
            "notice_site_code",
            "notice_site",
            "problem_cause",
        }
        yunda_fields = {"ship_no", "classes_type", "prob_text", "site_id"}
        if platform == "ronghui" and "attachments" in payload:
            ronghui_fields.add("attachments")
        expected = ronghui_fields if platform == "ronghui" else yunda_fields
        if payload_fields != expected:
            raise GovernedAdapterError(
                f"publish payload fields do not match platform {platform!r}"
            )
        result["payload"] = payload
        return result

    if action in {"process", "lookup"}:
        # 原页处理动作：kind/operation 指定原页按钮，item 只用来在原平台找到记录（Agent 重新读取），
        # payload 是对话框里填的内容（shared/original_page_actions.py 按原页规则检查）。
        result["kind"] = params["kind"]
        result["operation"] = params["operation"]
        result["item"] = dict(params.get("item") or {})
        result["payload"] = dict(params.get("payload") or {})
        return result

    if action == "upload_attachment":
        result["payload"] = {
            "file_path": params["file_path"],
            "purpose": _clean(params.get("purpose")),
            "file_name": _clean(params.get("file_name")),
            # The caller owns the file lifecycle.  Never let this adapter
            # delete an arbitrary path after upload.
            "delete_after_upload": False,
        }
        return result

    raise GovernedAdapterError(f"unsupported governed customer-service action: {action}")


def _error_from_response(response: dict[str, Any]) -> dict[str, Any]:
    nested = response.get("error")
    if isinstance(nested, dict):
        message = _clean(nested.get("message") or nested.get("error"))
        code = _clean(nested.get("error_code") or nested.get("code"))
    else:
        message = _clean(nested)
        code = ""
    data = response.get("data")
    if isinstance(data, dict):
        nested_data = data.get("data") if isinstance(data.get("data"), dict) else data
        message = message or _clean(nested_data.get("message") or nested_data.get("error"))
        code = code or _clean(nested_data.get("error_code"))
    return {
        "error": message or "governed TMS target reported failure",
        "error_code": code or _clean(response.get("error_code")) or "TMS_TARGET_FAILED",
    }


def _business_payload(response: dict[str, Any]) -> dict[str, Any]:
    payload = response
    envelope_keys = {
        "ok",
        "data",
        "error",
        "error_code",
        "evidence",
        "cost_sec",
        "status",
        "deprecated",
        "postcondition_evidence",
    }
    for _ in range(5):
        nested = payload.get("data")
        if not isinstance(nested, dict) or not set(payload).issubset(envelope_keys):
            break
        payload = nested
    return payload


def _record_count(payload: dict[str, Any]) -> int:
    for key in ("rows", "records", "items"):
        if isinstance(payload.get(key), list):
            return len(payload[key])
    stats = payload.get("stats")
    if isinstance(stats, dict):
        for key in ("deduped", "returned", "fetched"):
            value = stats.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
    return 1


def _pagination_complete(payload: dict[str, Any], response: dict[str, Any]) -> bool:
    evidence = response.get("evidence")
    if isinstance(evidence, dict) and evidence.get("pagination_complete") is True:
        return True
    stats = payload.get("stats")
    if isinstance(stats, dict):
        returned = stats.get("returned")
        total = stats.get("total")
        if (
            isinstance(returned, int)
            and not isinstance(returned, bool)
            and isinstance(total, int)
            and not isinstance(total, bool)
        ):
            return returned >= total
    return True


def _unified_result(
    *,
    target: str,
    original_params: dict[str, Any],
    response: dict[str, Any],
    write: bool,
) -> dict[str, Any]:
    observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    platform = _clean(original_params.get("platform"))
    source_system = platform if platform and platform != "all" else (
        "ronghui,yunda" if target == "receipts_sync" else "ronghui"
    )
    meta = {
        "source_system": source_system,
        "account_id": _clean(original_params.get("account_id")),
        "observed_at": observed_at,
        "record_count": 0,
        "pagination_complete": False,
        "evidence_refs": [],
    }
    if response.get("error"):
        code = _clean(response.get("error_code")) or "TMS_TARGET_FAILED"
        if code in {"AUTH_REQUIRED", "AUTH_PENDING_CODE"}:
            code = "LOGIN_REQUIRED"
        return {
            "status": "FAILED",
            "data": {},
            "meta": meta,
            "warnings": [],
            # ToolExecutor treats any non-null ``error`` as a failed process
            # envelope.  Keep the classified code at the top level as well
            # so the orchestration adapter can preserve LOGIN_REQUIRED and
            # other governed failure classifications.
            "error_code": code,
            "error": {
                "code": code,
                "message": _clean(response.get("error")) or "governed TMS target failed",
                "retryable": False,
            },
        }

    payload = _business_payload(response)
    meta["record_count"] = _record_count(payload)
    meta["pagination_complete"] = _pagination_complete(payload, response)
    identifier = _clean(
        original_params.get("external_id")
        or original_params.get("waybill_no")
        or original_params.get("receipt_id")
        or original_params.get("direction")
        or "result"
    )
    meta["evidence_refs"] = [
        f"{target}:{source_system}:{meta['account_id'] or 'unscoped'}:{identifier}:{observed_at}"
    ]
    proof_items = response.get("postcondition_evidence")
    if write and isinstance(proof_items, list):
        verified_proofs: dict[str, dict[str, Any]] = {}
        reported: dict[str, bool] = {}
        evidence_ref = str(meta["evidence_refs"][0])
        for index, item in enumerate(proof_items):
            if not isinstance(item, dict):
                continue
            key = str(index)
            proof = {
                "condition": _clean(item.get("condition")),
                "verified": item.get("verified") is True,
                "observed_at": observed_at,
                "evidence_ref": evidence_ref,
            }
            details = item.get("details")
            if isinstance(details, dict):
                proof["details"] = details
            verified_proofs[key] = proof
            reported[key] = proof["verified"]
        if verified_proofs:
            meta["postconditions"] = reported
            meta["postcondition_evidence"] = verified_proofs
    warnings = payload.get("warnings")
    return {
        "status": "SUCCESS",
        "data": payload,
        "meta": meta,
        "warnings": warnings if isinstance(warnings, list) else [],
        "error": None,
    }


def _with_postcondition(
    response: dict[str, Any],
    *,
    condition: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    result = dict(response)
    result["postcondition_evidence"] = [
        {
            "condition": condition,
            "verified": True,
            "details": details,
        }
    ]
    return result


def _source_confirmed(value: Any) -> bool:
    return isinstance(value, dict) and (
        value.get("success") is True or value.get("ok") is True
    )


def _write_failure(message: str, code: str = "POSTCONDITION_UNVERIFIED") -> dict[str, Any]:
    return {"error": message, "error_code": code}


def validate_receipts_sync_response(
    response: dict[str, Any],
    _params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Require the source response itself to prove complete pagination."""

    if response.get("error"):
        return response
    payload: Any = response
    for _ in range(4):
        if not isinstance(payload, dict) or isinstance(payload.get("stats"), dict):
            break
        nested = payload.get("data")
        if not isinstance(nested, dict):
            break
        payload = nested
    if not isinstance(payload, dict):
        return {"error": "receipt sync returned no auditable payload", "error_code": "INVALID_RESPONSE"}
    warnings = payload.get("warnings")
    stats = payload.get("stats")
    sources = stats.get("sources") if isinstance(stats, dict) else None
    if warnings not in (None, []) or not isinstance(sources, list) or not sources:
        return {
            "error": "receipt sync did not prove all requested sources completed",
            "error_code": "INCOMPLETE_SOURCE_EVIDENCE",
        }
    for source in sources:
        if not isinstance(source, dict):
            return {"error": "receipt source evidence is invalid", "error_code": "INVALID_SOURCE_EVIDENCE"}
        fetched = source.get("fetched")
        total = source.get("total")
        attachment_errors = source.get("attachment_errors", 0)
        if (
            isinstance(fetched, bool)
            or not isinstance(fetched, int)
            or isinstance(total, bool)
            or not isinstance(total, int)
            or fetched < total
            or bool(source.get("truncated"))
            or attachment_errors != 0
        ):
            return {
                "error": "receipt source pagination or attachment evidence is incomplete",
                "error_code": "INCOMPLETE_SOURCE_EVIDENCE",
            }
    response = dict(response)
    response["evidence"] = {
        "pagination_complete": True,
        "source": [
            {
                "platform": source.get("platform"),
                "direction": source.get("direction"),
                "fetched": source.get("fetched"),
                "total": source.get("total"),
            }
            for source in sources
        ],
    }
    return _with_postcondition(
        response,
        condition="internal_receipt_projection_returned",
        details={
            "sources": len(sources),
            "pagination_complete": True,
        },
    )


def validate_receipts_audit_response(
    response: dict[str, Any],
    params: dict[str, Any],
) -> dict[str, Any]:
    if response.get("error"):
        return response
    payload = _business_payload(response)
    verification = payload.get("verification")
    codes = RECEIPT_AUDIT_STATUS_CODES.get(_clean(params.get("platform")).lower(), {})
    expected_status = codes.get(_clean(params.get("result")).lower(), "")
    if (
        not isinstance(verification, dict)
        or verification.get("verified") is not True
        or _clean(verification.get("audit_status")) != expected_status
        or _clean(verification.get("waybill_no")) != _clean(params.get("waybill_no"))
        or not _clean(verification.get("external_id"))
        or not _valid_observed_at(verification.get("observed_at"))
        or (
            _clean(params.get("result")).lower() == "passed_no_return"
            and _clean(verification.get("returnbill_status")) != "已完结"
        )
    ):
        return _write_failure("receipt audit read-back did not match the approved entity and result")
    return _with_postcondition(
        response,
        condition="third_party_receipt_audit_confirmed",
        details={
            "platform": _clean(params.get("platform")),
            "external_id": _clean(verification.get("external_id")),
            "waybill_no": _clean(verification.get("waybill_no")),
            "audit_status": expected_status,
            "source_observed_at": _clean(verification.get("observed_at")),
        },
    )


def validate_clock_in_response(
    response: dict[str, Any],
    params: dict[str, Any],
) -> dict[str, Any]:
    if response.get("error"):
        return response
    payload = _business_payload(response)
    if not (
        payload.get("first_success") is True
        and payload.get("second_success") is True
        and isinstance(payload.get("first_response"), dict)
        and payload["first_response"].get("success") is True
        and isinstance(payload.get("second_response"), dict)
        and payload["second_response"].get("success") is True
    ):
        return _write_failure("both clock-in source responses were not explicitly successful")
    return _with_postcondition(
        response,
        condition="both_third_party_clock_ins_confirmed",
        details={
            "account_id": _clean(params.get("account_id")),
            "sitecode": _clean(params.get("sitecode")),
            "sitefbcode": _clean(params.get("sitefbcode")),
            "sitename": _clean(params.get("sitename")),
            "sitefbname": _clean(params.get("sitefbname")),
            "first_type": _clean(params.get("first_type")),
            "second_type": _clean(params.get("second_type")),
        },
    )


def _external_upload_ref(value: Any, *, local_file_path: str) -> str:
    if not isinstance(value, dict):
        return ""
    for key in (
        "save_pos",
        "SAVE_POS",
        "url",
        "path",
        "file_id",
        "id",
    ):
        candidate = _clean(value.get(key))
        if candidate and candidate != local_file_path:
            return candidate
    nested = value.get("data")
    return (
        _external_upload_ref(nested, local_file_path=local_file_path)
        if isinstance(nested, dict)
        else ""
    )


def validate_customer_write_response(
    action: str,
    response: dict[str, Any],
    params: dict[str, Any],
) -> dict[str, Any]:
    if response.get("error"):
        return response
    payload = _business_payload(response)
    source_result = payload.get("result")
    # Replies and Yunda publications require the adapter's independent readback.
    if action in {"reply", "process"} or (action == "publish" and params.get("platform") == "yunda"):
        confirmed = payload.get("verified") is True
    elif action == "upload_attachment":
        # The platform's answer turned into the attachment the pages save (shared/original_page_attachments.py).
        attachment = payload.get("attachment")
        confirmed = isinstance(attachment, dict) and bool(_clean(attachment.get("file_path")))
    else:
        confirmed = _source_confirmed(source_result)
    if not confirmed:
        if action == "publish" and params.get("platform") == "yunda":
            return _write_failure("韵达登记未通过原站核对，勿重复发布。", "WRITE_OUTCOME_UNKNOWN")
        return _write_failure(f"customer-service {action} source response did not confirm success")

    conditions = {
        "mark_read": "third_party_read_state_confirmed",
        "reply": "third_party_reply_confirmed",
        "publish": "third_party_problem_publish_confirmed",
        "upload_attachment": "third_party_attachment_upload_confirmed",
        "process": "third_party_process_confirmed",
    }
    condition = conditions.get(action)
    if condition is None:
        return _write_failure("unsupported customer-service write postcondition")

    details: dict[str, Any] = {
        "platform": _clean(params.get("platform")),
        "account_id": _clean(params.get("account_id")),
    }
    if action in {"mark_read", "reply"}:
        expected_id = _clean(params.get("external_id"))
        if not expected_id or _clean(payload.get("external_id")) != expected_id:
            return _write_failure("customer-service response did not confirm the approved external ID")
        details["external_id"] = expected_id
    elif action == "process":
        expected_id = _clean((params.get("item") or {}).get("external_id"))
        if not expected_id or _clean(payload.get("external_id")) != expected_id:
            return _write_failure("original-page processing did not confirm the approved record")
        details.update({"external_id": expected_id, "kind": _clean(params.get("kind")),
                        "operation": _clean(params.get("operation"))})
    elif action == "publish":
        external_id = _clean(payload.get("external_id"))
        if not external_id:
            return _write_failure("customer-service publish returned no external ID")
        images = (params.get("payload") or {}).get("attachments")
        if images:
            if (payload.get("verified") is not True or not isinstance(source_result, dict)
                    or type(source_result.get("verified_images")) is not int
                    or source_result.get("verified_images") != len(images)):
                return _write_failure("未确认问题件及全部图片，请在原平台核对，勿重复发布。", "WRITE_OUTCOME_UNKNOWN")
            details["verified_images"] = len(images)
        details["external_id"] = external_id
    else:
        upload_ref = _clean((payload.get("attachment") or {}).get("file_path")) or _external_upload_ref(
            source_result,
            local_file_path=_clean(params.get("file_path")),
        )
        if not upload_ref:
            return _write_failure("attachment upload returned no server-side file reference")
        details["upload_ref_sha256"] = hashlib.sha256(upload_ref.encode("utf-8")).hexdigest()
    return _with_postcondition(response, condition=condition, details=details)
