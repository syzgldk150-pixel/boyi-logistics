"""Look up a single shipment for the operator. Label data is read separately from the carrier."""

from __future__ import annotations

from http import HTTPStatus

from console.services.waybill_printing import PLATFORM_LABEL_SOURCES, PRINT_NUMBER, platform_print_target
from shared.waybill_links import normalize_waybill_status, stored_waybill_text


_ORIGINALS = (*PLATFORM_LABEL_SOURCES, "best")


def _original(query_number, platforms, *, manual=None):
    # A choice for the user, never a cross-platform probe or an automatic retry.
    info = {"query_number": query_number, "number": query_number, "platforms": list(platforms)}
    if manual:
        info.update(number=stored_waybill_text(manual["linked_waybill_no"]).strip(), manual_id=manual["id"],
                    receipt_required=manual.get("receipt_required") in (1, "1"))
    return {"waybill": None, "original": info}


def _lookup(repository, number: str) -> dict:
    row = repository.get_waybill_by_no(number)
    if row is None:
        manual = repository.get_manual_waybill_by_linked_no(number)
        if manual is None:
            return _original(number, _ORIGINALS)
        if (not manual.get("id") or manual.get("linked_waybill_no") != number
                or manual.get("linked_platform") not in _ORIGINALS):
            raise LookupError("平台单号与博益单绑定信息不一致，请核对单号和平台。")
        if normalize_waybill_status(manual.get("status")) == "cancelled":
            raise LookupError("绑定的博益单已作废，不能打印。")
        return _original(number, (manual["linked_platform"],), manual=manual)
    # MySQL comparisons may be case-insensitive. Never turn a near match into a print job.
    if row.get("waybill_no") != number or not row.get("id"):
        raise LookupError("查询单号与运单记录不完全一致，请核对大小写和单号。")
    if normalize_waybill_status(row.get("status")) == "cancelled":
        raise LookupError("运单已作废，不能打印。")
    if row.get("source") == "best":
        return _original(number, ("best",))

    carrier = row
    if row.get("source") == "manual":
        platform = row.get("linked_platform")
        linked_no = stored_waybill_text(row.get("linked_waybill_no")).strip()
        if platform not in _ORIGINALS or not PRINT_NUMBER.fullmatch(linked_no):
            raise LookupError("该单没有绑定有效的平台运单，请核实绑定或输入平台主单号。")
        if platform == "best":
            return _original(number, (platform,), manual=row)
        carrier = repository.get_waybill_by_no(linked_no, source=platform)
        if carrier is None:
            return _original(number, (platform,), manual=row)

    target = platform_print_target(row, lambda platform, linked_no: carrier)
    if target is None:
        raise LookupError("该运单来源不支持原站打印，请核实平台主单号。")
    platform = target["platform"]
    receipt = carrier.get("receipt_required")
    required = {1: True, "1": True, 0: False, "0": False}.get(receipt)
    label_types = ["main", "child"]
    if required:
        label_types.append("receipt")
    # Keep the original row identity, including a BY link, for the preview and print-log checks.
    return {"waybill": {
        "id": row["id"], "source": row["source"], "waybill_no": number,
        "platform": platform, "platform_name": PLATFORM_LABEL_SOURCES[platform],
        "platform_no": target["waybill_no"], "open_date": target["open_date"],
        "destination_site": stored_waybill_text(carrier.get("destination_site")),
        "quantity": stored_waybill_text(carrier.get("quantity_lines")),
        "receipt_required": required, "label_types": label_types,
    }}


def dispatch(app, handler, path, query):
    user = handler.current_admin_user
    if user.get("is_legacy_basic_auth") or not user.get("id"):
        app._send_json(handler, HTTPStatus.FORBIDDEN, {"ok": False, "message": "请使用后台账号登录后查询标签。"})
        return
    can_print = app._is_super_admin_user(user) or "waybill.write:operate" in user.get("access_permissions", ())
    if path == "/electronic-labels":
        page = app.template_env.get_template("electronic_labels.html")
        app._send_html(handler, page.render(app_title=app.settings.app_title, can_print=can_print))
        return

    values = query.get("number", ())
    number = values[0].strip() if len(values) == 1 else ""
    if set(query) != {"number"} or not PRINT_NUMBER.fullmatch(number):
        app._send_json(handler, HTTPStatus.BAD_REQUEST, {
            "ok": False, "message": "请只输入一个 4 至 40 位的运单号，可包含字母、数字和短横线。",
        })
        return
    try:
        result = _lookup(app.repository, number)
    except ValueError:
        app._send_json(handler, HTTPStatus.CONFLICT, {
            "ok": False, "message": "此单号匹配多条运单，请先在寄件运单查询中核对来源。",
        })
    except LookupError as exc:
        app._send_json(handler, HTTPStatus.CONFLICT, {"ok": False, "message": str(exc)})
    except Exception:
        app._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "运单读取失败，请稍后重试。"})
    else:
        app._send_json(handler, HTTPStatus.OK, {"ok": True, "can_print": can_print, **result})
