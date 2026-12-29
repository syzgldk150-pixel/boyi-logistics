"""Feishu JSON 2.0 order views. Only selected draft, revision and opaque choices are callbacks."""
from __future__ import annotations

import json
from typing import Any

from agent.waybill_order.contract import CARRIERS, FIELDS, LABELS, OrderError

PHASES = {"inquiry": "图片询价", "draft": "补充开单资料", "quoting": "正在查价", "quoted": "三家报价",
          "failed": "查询未完成", "selected": "核对开单方案", "checking": "正在复核", "submitting": "平台受理中",
          "unknown": "待查回原单", "link_pending": "待关联博益单", "issued": "已查回平台主单"}
TRIAL = ("receiver_address", "weight_kg", "volume_m3")
ENTRY = ("sender_name", "sender_phone", "sender_address", "receiver_name", "receiver_phone", "receiver_address",
         "goods_name_lines", "package_type_lines", "quantity_lines", "weight_kg", "volume_m3", "destination_site",
         "delivery_method", "payment_method", "receipt_required", "remark")
LIMIT = 27_000
SCOPE = {"ticket": "本票加收信息", "site": "网点加收信息 · 请自行核对适用范围", "unverified": "加收信息未核实"}


def _text(value):
    return {"tag": "plain_text", "content": str(value)}


def _line(value):
    return {"tag": "div", "text": _text(value)}


def _button(view, label, action, *, primary=False, form=False, **choice):
    value = {"order_action": action, "id": view["id"], "version": view["version"], **choice}
    element = {"tag": "button", "text": _text(label), "type": "primary" if primary else "default",
               "behaviors": [{"type": "callback", "value": value}]}
    if form:
        element.update(name="send_" + action, form_action_type="submit")
    return element


def _input_limit(key):
    return min(1000, FIELDS[key].get("maxLength", 2))


def form_block(view):
    if view.get("manual_id"):
        return "资料来自已保存的博益单。如需修改，请在后台原单修改后重新询价。"
    for key, value in view["fields"].items():
        if isinstance(value, str) and len(value.encode("utf-16-le")) // 2 > _input_limit(key):
            return f"{LABELS[key]}超过卡片输入长度，已保留完整资料。请从博益后台打开此票核对和修改。"
    return ""


def _form(view):
    trial = view["kind"] == "inquiry"
    elements = []
    for key in TRIAL if trial else ENTRY:
        value = view["fields"].get(key, "")
        if isinstance(value, bool):
            value = "是" if value else "否"
        label = LABELS[key]
        if key == "receipt_required":
            label += "（是 / 否）"
        if trial and key == "volume_m3":
            label += " · 可留空试算"
        item = {"tag": "input", "name": key, "default_value": value, "label": _text(label),
                "placeholder": _text("请填写" + LABELS[key]), "max_length": _input_limit(key)}
        if key.endswith("_lines") or key in {"remark", "receiver_address", "sender_address"}:
            item.update(input_type="multiline_text", rows=2)
        elements.append(item)
    elements.append(_button(view, "查三家报价", "quote", primary=True, form=True))
    if trial:
        elements.append(_button(view, "转为开单", "convert", form=True))
    else:
        elements.append(_button(view, "保存草稿", "save", form=True))
    return {"tag": "form", "name": "order_entry", "elements": elements}


def _frame(title, elements, *, done=False):
    return {"schema": "2.0", "config": {"enable_forward": False, "update_multi": True,
            "summary": {"content": "博益物流 · 私聊开单记录"}},
            "header": {"title": _text(title), "template": "green" if done else "blue"},
            "body": {"direction": "vertical", "elements": elements}}


def _order_summary(view):
    fields = view["fields"]
    if view["kind"] == "inquiry":
        return "\n".join(f"{LABELS[k]}  {fields[k]}" for k in TRIAL if fields.get(k))
    return "\n".join(f"{LABELS[k]}  {('是' if fields[k] else '否') if isinstance(fields[k], bool) else fields[k]}"
                     for k in ENTRY if k in fields and fields[k] != "")


def _notice(mode, notice):
    scope = notice["scope"]
    prompt = "\n".join(notice["lines"]) or ("原站未显示本票提示" if scope == "ticket" else "未取得本票加收提示")
    lines = [f"{mode} · {notice['site'] or '网点待核实'}", SCOPE[scope], prompt]
    if notice.get("site_details"):
        lines += ["网点信息", *notice["site_details"]]
    return "\n".join(lines)


def _offer_line(offer):
    name = offer["label"]
    if offer["product"] and offer["product"] not in name:
        name += " · " + offer["product"]
    if offer["delivery"] not in name:
        name += " · " + offer["delivery"]
    if offer["service_name"]:
        name += " · " + offer["service_name"]
    return f"{name}   ¥{offer['amount']}"


def _provider(view, provider):
    parts = [{"tag": "hr"}, _line(provider["name"])]
    offers = provider["offers"]
    can_choose = view["kind"] == "order" and view["editable"]
    if provider["error"]:
        parts.append(_line(provider["error"]))
    for item in offers:
        parts.append(_line(_offer_line(item)))
        if can_choose and item["id"] != view["selected"]:
            parts.append(_button(view, f"选择{provider['name']} · {item['delivery']}", "select", offer=item["id"]))
    if not provider["notices"]:
        parts.append(_line("未取得加收信息，请核对原站。"))
    for mode, notice in provider["notices"].items():
        parts.append(_line(_notice(mode, notice)))
        for option in notice["choices"]:
            if view["editable"] and option["value"] != notice["selected"]:
                parts.append(_button(view, "选服务并重新查价 · " + option["label"], "service", choice=option["value"]))
    if provider["details"]:
        parts.append(_line("原站明细\n" + "\n".join(provider["details"])))
    if provider["warnings"]:
        parts.append(_line("\n".join(provider["warnings"])))
    return parts


def _size(card):
    return len(json.dumps(card, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


def _text_parts(text, limit=1500):
    """Keep each source condition together whenever it fits in one element."""
    offset = 0
    while offset < len(text):
        end = min(offset + limit, len(text))
        if end < len(text):
            boundary = text.rfind("\n", offset, end)
            if boundary >= offset:
                end = boundary + 1
        yield _line(text[offset:end])
        offset = end


def _split(elements):
    # Large site bulletins stay complete. Split into pages instead of clipping conditions.
    pages = [[]]
    for item in elements:
        items = [item]
        if item["tag"] == "div":
            items = _text_parts(item["text"]["content"])
        for part in items:
            if _size(pages[-1]) + _size(part) > LIMIT - 3800 or len(pages[-1]) >= 38:
                pages.append([])
            pages[-1].append(part)
    return pages


def _paged(view, title, elements, page):
    pages = _split(elements)
    if not 0 <= page < len(pages):
        page = 0
    body = pages[page]
    if len(pages) > 1:
        body = [_line(f"第 {page + 1} / {len(pages)} 页"), *body]
        if page:
            body.append(_button(view, "上一页", "page", page=page - 1))
        if page + 1 < len(pages):
            body.append(_button(view, "继续查看报价与网点", "page", page=page + 1))
    card = _frame(title, body, done=view["phase"] == "issued")
    if _size(card) > LIMIT:
        raise OrderError("本票资料过长，请在博益后台运单录入查看。")
    return card


def order_card(view, *, edit=False, hint="", page=0):
    trial = view["kind"] == "inquiry"
    title = "博益物流 · " + PHASES[view["phase"]]
    body: list[dict[str, Any]] = []
    if hint:
        body.append(_line(hint))
    if view.get("message"):
        body.append(_line(view["message"]))
    if view.get("review_reason") and view.get("review_reason") != view.get("blocked"):
        body.append(_line(view["review_reason"]))
    if view.get("receipt"):
        receipt = view["receipt"]
        body.append(_line(f"{CARRIERS[receipt['platform']]}  {receipt['number']}\n平台系统价  ¥{receipt['system_price']}"))
    if view["phase"] in {"unknown", "submitting", "link_pending"}:
        body.append(_button(view, "核对本地关联" if view["phase"] == "link_pending" else "只查原单",
                            "reconcile", primary=True))
    blocked_form = form_block(view) if view["editable"] else ""
    if blocked_form:
        body.append(_line(blocked_form))
    form = view["editable"] and not blocked_form and (edit or (not view.get("providers") and not view.get("receipt")))
    recognition = view.get("recognition") or {}
    if recognition.get("suggested"):
        body.append(_line("识别建议 · " + "、".join(LABELS[k] for k in recognition["suggested"]) + "，请核对原图。"))
    if recognition.get("uncertain"):
        body.append(_line("待核对 · " + "、".join(LABELS[k] for k in recognition["uncertain"] if k in LABELS)))
    if form:
        if not trial:
            body.append(_line("只填写本票资料。平台系统价和加收信息分开展示。"))
        body.append(_form(view))
    else:
        summary = _order_summary(view)
        if summary:
            body.append(_line(summary))
        if view.get("volume_defaulted"):
            body.append(_line(f"体积未填，本次按 {view['volume']} 立方米试算。转为开单后需手填实际体积。"))
        if view["editable"] and not blocked_form:
            body.append(_button(view, "修改询价资料" if trial else "修改开单资料", "edit"))
        if view.get("providers"):
            body.append(_line("以下为平台系统价。加收按原站文字单列，由本人判断。"))
            for provider in view["providers"]:
                body.extend(_provider(view, provider))
    if trial and view["editable"] and not form:
        body.append(_button(view, "转为开单", "convert", primary=True))
    if view["phase"] == "selected" and not form:
        offer = next(item for provider in view["providers"] for item in provider["offers"]
                     if item["id"] == view["selected"])
        body += [{"tag": "hr"}, _line("已选择 " + CARRIERS[offer["platform"]] + " · " + _offer_line(offer))]
        if view["can_confirm"]:
            body.append(_button(view, "确认价格并正式开单", "confirm", primary=True, offer=offer["id"]))
        else:
            body.append(_line(view["blocked"] or "正式开单暂不可用。"))
    if not form:
        if view["editable"] and (view.get("providers") or blocked_form):
            body.append(_button(view, "重新查三家" if view.get("providers") else "查三家报价", "reprice"))
        body.append(_button(view, "刷新本票状态", "status"))
    return _paged(view, title, body, page)


def index_card(items):
    body = [_line("选择要继续处理的本人记录。")]
    for row in items:
        summary = row["number"] or " · ".join(s for s in (row["recipient"][:12], row["goods"][:14]) if s)
        source = "Codex · " if row.get("from_codex") else ""
        body.append(_button(row, source + PHASES[row["phase"]] + " · " + (summary or "待补资料"), "open"))
    return _frame("博益物流 · 最近开单", body)
