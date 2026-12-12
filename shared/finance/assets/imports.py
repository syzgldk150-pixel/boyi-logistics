"""Preview and confirm one batch of existing fixed assets, with no GL side effects."""

import json

from shared.finance.assets.cards import parse_card
from shared.finance.assets.calc import METHODS, ZERO, is_original_card
from shared.finance.db import fetchall, json_text, request_sha256
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.xlsx import read_xlsx_rows

IMPORT_COLUMNS = {
    "code": "资产编码",
    "name": "资产名称",
    "category_code": "类别编码",
    "start_date": "开始使用日期（YYYY-MM-DD）",
    "entry_month": "录入期间（YYYY-MM）",
    "original_value": "原值",
    "opening_accumulated": "期初累计折旧",
    "department": "使用部门",
    "user_name": "使用人",
    "location": "地点",
    "spec": "规格型号",
    "quantity": "数量",
    "method": "折旧方法",
    "months": "使用月份",
    "residual_rate": "残值率（%）",
    "expense_account": "费用科目",
    "accum_account": "累计折旧科目",
    "note": "备注",
}
MAX_CARDS = 200


class AssetImportMixin:
    def _prepare_assets(self, cursor, rows):
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CARDS:
            raise FinanceValidationError("每批请填 1 至 200 张存量资产卡片。")
        settings = self._load_settings(cursor, lock="FOR SHARE")
        cursor.execute("SELECT * FROM finance_asset_categories WHERE is_active=1 FOR SHARE")
        categories = {str(row["code"]): row for row in fetchall(cursor)}
        codes = set()
        errors = []
        cards = []
        for line, raw in enumerate(rows, 2):
            try:
                if (
                    not isinstance(raw, dict)
                    or set(raw) != set(IMPORT_COLUMNS)
                    or not all(isinstance(v, str) for v in raw.values())
                ):
                    raise FinanceValidationError("请使用资产卡片模板填写。")
                data = dict(raw)
                category = categories.get(data.pop("category_code"))
                if not category:
                    raise FinanceValidationError("类别编码不存在或已停用。")
                data["category_id"] = category["id"]
                if data["method"]:
                    methods = {v: k for k, v in METHODS.items()}
                    data["method"] = methods.get(data["method"], data["method"])
                if not data["code"] or not data["opening_accumulated"]:
                    raise FinanceValidationError("请填写资产编码和期初累计折旧，没有折旧请填 0。")
                card = parse_card(data, category)
                if not is_original_card(card):
                    raise FinanceValidationError("仅导入存量资产，开始使用月应早于录入月。")
                self._check_card(cursor, card, settings["start_month"])
                code = card["code"].casefold()
                if code in codes:
                    raise FinanceValidationError("同批资产编码重复。")
                codes.add(code)
                self._require_unique_code(cursor, card["code"], 0)
                cards.append(card)
            except FinanceError as exc:
                errors.append({"line": line, "message": exc.message})
        return cards, errors

    def preview_assets(self, data):
        try:
            sheet = read_xlsx_rows(data, max_rows=MAX_CARDS + 1, max_cols=64)
        except Exception:
            raise FinanceValidationError("无法读取文件，请使用资产模板，每批最多 200 行。") from None
        if not sheet or sheet[0] != list(IMPORT_COLUMNS.values()):
            raise FinanceValidationError("资产表头不匹配，请下载模板并保留所有列。")
        while len(sheet) > 1 and not any(sheet[-1]):
            sheet.pop()
        if any(any(row[len(IMPORT_COLUMNS) :]) for row in sheet[1:]):
            raise FinanceValidationError("模板外存在其他列，请检查文件。")
        rows = [dict(zip(IMPORT_COLUMNS, row + [""] * len(IMPORT_COLUMNS))) for row in sheet[1:]]
        if len(json_text(rows).encode()) > 490000:
            raise FinanceValidationError("内容过长，请分批试导。")

        def work(cursor):
            cards, errors = self._prepare_assets(cursor, rows)
            if errors:
                return {"errors": errors, "count": len(rows)}
            return {
                "errors": [],
                "count": len(cards),
                "rows": rows,
                "cards": json.loads(json_text(cards)),
                "original": format(sum((c["original_value"] for c in cards), ZERO), ".4f"),
                "accumulated": format(sum((c["opening_accumulated"] for c in cards), ZERO), ".4f"),
                "digest": request_sha256("asset.preview", "cards", cards),
            }

        return self._read(work)

    def import_assets(self, payload, *, request_id, actor):
        if set(payload) != {"rows", "digest"}:
            raise FinanceValidationError("请先试导并核对卡片。")

        def work(cursor):
            cards, errors = self._prepare_assets(cursor, payload["rows"])
            if errors:
                raise FinanceValidationError(f"第 {errors[0]['line']} 行：{errors[0]['message']}")
            if request_sha256("asset.preview", "cards", cards) != payload["digest"]:
                raise FinanceValidationError("卡片或类别参数已变化，请重新试导。")
            for month in sorted({card["entry_month"] for card in cards}):
                self._lock_open_period(cursor, month)
            ids = [self._insert_asset_card(cursor, card, actor) for card in cards]
            return {"count": len(ids), "ids": ids}

        return self._write(
            request_id=request_id,
            action="asset.import",
            target_type="asset",
            target_id=actor.actor_id,
            payload=payload,
            actor=actor,
            work=work,
        )
