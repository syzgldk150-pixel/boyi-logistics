"""Personal auxiliary-book filters. Never store query results or accept an owner from a form."""

import json

from shared.finance.auxiliary.reports import _optional_account, _range, parse_category, object_key
from shared.finance.db import fetchall, json_text
from shared.finance.errors import FinanceValidationError


def _filters(data):
    fields = {
        "view",
        "category",
        "second",
        "key",
        "second_key",
        "start",
        "end",
        "columns",
        "account",
        "include_closing",
        "ytd",
    }
    if (
        not isinstance(data, dict)
        or set(data) - fields
        or any(v is not None and not isinstance(v, str) for v in data.values())
    ):
        raise FinanceValidationError("查询方案字段无效。")
    view = data.get("view")
    if view not in ("balance", "multi", "ledger", "columns"):
        raise FinanceValidationError("请选择辅助报表。")
    start, end, *_ = _range(data.get("start"), data.get("end"))
    result = {"view": view, "start": start, "end": end, "account": _optional_account(data.get("account")) or ""}
    for flag in ("include_closing", "ytd"):
        if data.get(flag, "0") not in ("0", "1"):
            raise FinanceValidationError("方案选项无效。")
        result[flag] = data.get(flag, "0")
    if view == "columns":
        if not result["account"] or data.get("columns") not in ("children", "leaves"):
            raise FinanceValidationError("请选择分栏和上级科目。")
        result["columns"] = data["columns"]
        return result
    result["category"] = parse_category(data.get("category"))
    if view == "multi" or (view == "ledger" and data.get("second")):
        result["second"] = parse_category(data.get("second"))
        if result["category"] == result["second"]:
            raise FinanceValidationError("两个辅助类别不能相同。")
    if view == "ledger":
        for category, key in (("category", "key"), ("second", "second_key")):
            if category in result:
                if key not in data or (not data[key] and not result["account"]):
                    raise FinanceValidationError("请选择对象，未指定时请选择具体科目。")
                result[key] = object_key(result[category], data[key])
    return result


class PresetsMixin:
    def query_presets(self, owner):
        def work(cursor):
            cursor.execute(
                "SELECT id,name,filters,is_default FROM finance_query_presets WHERE owner_id=%s ORDER BY name,id",
                (str(owner),),
            )
            return [
                {
                    **r,
                    "is_default": bool(r["is_default"]),
                    "filters": json.loads(r["filters"]) if isinstance(r["filters"], (str, bytes)) else r["filters"],
                }
                for r in fetchall(cursor)
            ]

        return self._read(work)

    def change_preset(self, payload, *, request_id, actor):
        owner = actor.actor_id
        action = payload.get("action")
        fields = {
            "create": {"name", "filters"},
            "rename": {"id", "name"},
            "delete": {"id"},
            "default": {"id"},
            "unset": {"id"},
        }
        if not isinstance(action, str) or action not in fields or set(payload) != {"action", *fields[action]}:
            raise FinanceValidationError("查询方案操作或字段无效。")
        name = payload.get("name", "").strip() if isinstance(payload.get("name"), str) else ""
        if "name" in payload and (not name or len(name) > 48):
            raise FinanceValidationError("方案名称须为 1 至 48 个字。")
        target = payload.get("id")
        if action != "create" and (type(target) is not int or target < 1):
            raise FinanceValidationError("请选择已有方案。")

        def work(cursor):
            cursor.execute(
                "SELECT id,name FROM finance_query_presets WHERE owner_id=%s ORDER BY id FOR UPDATE", (owner,)
            )
            items = fetchall(cursor)
            if target and target not in {item["id"] for item in items}:
                raise FinanceValidationError("方案不存在或已删除。")
            if name and any(i["name"].casefold() == name.casefold() and i["id"] != target for i in items):
                raise FinanceValidationError("同名方案已存在。")
            if action == "create":
                if len(items) >= 50:
                    raise FinanceValidationError("个人方案最多保存 50 个。")
                cursor.execute(
                    "INSERT INTO finance_query_presets(owner_id,name,filters) VALUES(%s,%s,%s)",
                    (owner, name, json_text(_filters(payload["filters"]))),
                )
                return {"id": cursor.lastrowid}
            if action == "delete":
                cursor.execute("DELETE FROM finance_query_presets WHERE owner_id=%s AND id=%s", (owner, target))
            elif action == "rename":
                cursor.execute(
                    "UPDATE finance_query_presets SET name=%s WHERE owner_id=%s AND id=%s", (name, owner, target)
                )
            else:
                if action == "default":
                    cursor.execute("UPDATE finance_query_presets SET is_default=NULL WHERE owner_id=%s", (owner,))
                cursor.execute(
                    "UPDATE finance_query_presets SET is_default=%s WHERE owner_id=%s AND id=%s",
                    (1 if action == "default" else None, owner, target),
                )
            return {"id": target}

        return self._write(
            request_id=request_id,
            action="aux.preset",
            target_type="owner",
            target_id=owner,
            payload=payload,
            actor=actor,
            work=work,
        )
