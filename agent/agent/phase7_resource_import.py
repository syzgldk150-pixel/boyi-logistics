"""Import built-in and file-based Phase 7 workflow resources into MySQL."""

from __future__ import annotations

import json
import os
from pathlib import Path

from agent.workflow_resource_store import (
    get_saved_workflow_resources,
    get_workflow_resource,
    upsert_workflow_resource,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOCAL_RESOURCE_PATH = PROJECT_ROOT / "deploy" / "phase7_resources.json"

BUILTIN_RESOURCES: dict[str, dict] = {
    "phase7.delivery_status_bitable": {
        "resource_kind": "feishu_bitable",
        "base_token": "Fcm8b2H7wayK1UsYLjlcFmWhnMh",
        "table_id": "tblX96gGAuBfJrtW",
        "view_name": "未签收明细",
        "view_id": "veweDmbdIS",
        "business_purpose": "签收状态查询与更新",
    },
    "phase7.yunda_dispatch_forecast_bitable": {
        "resource_kind": "feishu_bitable",
        "base_token": "Et8sboZiSahfhYsa0i3c6hkwnXg",
        "table_id": "tblT43ay2KjeXdC0",
    },
    "phase7.yunda_send_waybills_bitable": {
        "resource_kind": "feishu_bitable",
        "base_token": "Fcm8b2H7wayK1UsYLjlcFmWhnMh",
        "table_id": "tblNHfIVVeaTBB7Y",
    },
    "phase7.yunda_send_waybills_sheet": {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "GILYss6KhhBBuRt9FPWcXbben7c",
        "sheet_id": "Sheet1",
        "sheet_title": "Sheet1",
        "business_purpose": "韵达寄件结果表",
        "sheet_header_constraints": {
            "A": ["5.14编号", "运单编号", "运单号"],
            "Y": ["发件日期", "日期"],
        },
        "sheet_range": "Sheet1!A2:A2",
        "clear_range": "Sheet1!A2:AD5000",
    },
    "phase7.delivery_status_webhook": {
        "resource_kind": "webhook_route",
        "path": "webhook/sign-status",
    },
    "phase7.scan_webhook": {
        "resource_kind": "webhook_route",
        "path": "webhook/phase7/scan",
    },
    "phase7.stats_webhook": {
        "resource_kind": "webhook_route",
        "path": "webhook/phase7/stats",
    },
    "automation.feishu_route.r7_departure_checkin": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.r7_departure_checkin",
    },
    "automation.feishu_route.r7_arrival_checkin": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.r7_arrival_checkin",
    },
    "automation.feishu_route.arrive_list": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.arrive_list",
    },
    "automation.feishu_route.send_order": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.send_order",
    },
    "automation.feishu_route.yunda_dispatch_forecast": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.yunda_dispatch_forecast",
    },
    "automation.feishu_route.yunda_send_waybills": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.yunda_send_waybills",
    },
    "automation.feishu_route.scan_codes": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.scan_codes",
    },
    "automation.feishu_route.arrival_stats": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.arrival_stats",
    },
    "automation.feishu_route.self_pickup_problem_upload": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.self_pickup_problem_upload",
    },
    "automation.feishu_route.split_pending_problem_upload": {
        "resource_kind": "feishu_route",
        "route_key": "builtin.split_pending_problem_upload",
    },
    "phase7.split_pending_source_sheet": {
        "spreadsheet_token": "F0NVsI5dlhaWugtw14YcmdrQnvh",
        "sheet_id": "8fc516",
        "sheet_title": "每日到货表",
        "business_purpose": "分批及有发未到问题件来源",
        "sheet_header_constraints": {
            "A": ["运单编号", "单号"],
            "E": ["件数"],
            "S": ["累计到货件数", "已到货件数", "到货件数"],
        },
        "range": "8fc516!A1:S5000",
    },
    "phase7.split_pending_target_sheet": {
        "spreadsheet_token": "F0NVsI5dlhaWugtw14YcmdrQnvh",
        "sheet_id": "bNhh7u",
        "range": "bNhh7u!A1:S1",
        "clear_range": "bNhh7u!A2:S5000",
    },
}

# Problem-action packages bind resource identities, never document locators.
# Split-pending and self-pickup use different reviewed worksheets in the same
# arrival workbook.  Keep their resource identities and locators independent.
for _problem_sheet_key in (
    "phase7.split_pending_source_sheet",
    "phase7.split_pending_target_sheet",
):
    BUILTIN_RESOURCES[_problem_sheet_key]["resource_kind"] = "feishu_sheet"
_SPLIT_PENDING_SOURCE = BUILTIN_RESOURCES["phase7.split_pending_source_sheet"]
_SELF_PICKUP_SOURCE_SHEET_ID = "UeBd3I"
_SELF_PICKUP_FORMULA_SOURCE_SHEET_ID = "8fc516"
BUILTIN_RESOURCES["phase7.self_pickup_source_sheet"] = {
    "resource_kind": "feishu_sheet",
    "spreadsheet_token": _SPLIT_PENDING_SOURCE["spreadsheet_token"],
    "sheet_id": _SELF_PICKUP_SOURCE_SHEET_ID,
    "sheet_title": "每日到货表",
    "formula_source_sheet_id": _SELF_PICKUP_FORMULA_SOURCE_SHEET_ID,
    "formula_source_range": f"{_SELF_PICKUP_FORMULA_SOURCE_SHEET_ID}!A1:S197",
    "business_purpose": "自提到货问题件来源",
    "sheet_header_constraints": dict(_SPLIT_PENDING_SOURCE["sheet_header_constraints"]),
    "range": f"{_SELF_PICKUP_SOURCE_SHEET_ID}!A1:S5000",
}

_SELF_PICKUP_SOURCE_KEY = "phase7.self_pickup_source_sheet"
_SHEET_LOCATOR_KEYS = (
    "resource_kind",
    "spreadsheet_token",
    "sheet_id",
    "range",
    "sheet_range",
    "formula_source_sheet_id",
    "formula_source_range",
)

# Some resources intentionally represent an entire spreadsheet document.  The
# arrival archive creates and reads date-named child sheets at runtime, so it
# must never be forced to bind one arbitrary worksheet from that document.
REVIEWED_RESOURCE_METADATA: dict[str, dict] = {
    "phase7.send_order_bitable": {
        "business_purpose": "当日寄件数据",
    },
    "phase7.stats_archive_sheet": {
        "resource_scope": "spreadsheet",
        "business_purpose": "到货统计归档",
    },
}


def _load_local_resource_file() -> dict[str, dict]:
    configured_path = str(os.getenv("PHASE7_RESOURCE_IMPORT_PATH") or "").strip()
    target = Path(configured_path) if configured_path else LOCAL_RESOURCE_PATH
    if not target.exists():
        return {}
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Phase 7 resource file must be a JSON object: {target}")
    return {str(key): value for key, value in data.items() if isinstance(value, dict)}


def import_phase7_resources() -> list[str]:
    imported: list[str] = []
    resource_map = dict(BUILTIN_RESOURCES)
    resource_map.update(_load_local_resource_file())
    for resource_key, config in resource_map.items():
        upsert_workflow_resource(resource_key, config, source="local-config-import")
        imported.append(resource_key)
    return imported


def repair_missing_fixed_automation_routes() -> list[str]:
    """Restore and reconcile code-owned fixed transport route descriptors.

    Route identities are part of the reviewed fixed command contract.
    They contain no tenant-selected document/account locator, so recreating a
    missing row is deterministic.  For the Feishu command routes, the route
    key is also code-owned: an old or manually-corrupted value would otherwise
    leave the command registry pointing at the wrong handler.  Reconcile only
    that one field and preserve every other field on an existing row, including
    tenant-owned metadata and locators.
    """

    repaired: list[str] = []
    keys = tuple(
        key for key, config in BUILTIN_RESOURCES.items()
        if config.get("resource_kind") in {"feishu_route", "webhook_route"}
    )
    saved = get_saved_workflow_resources(keys)
    for resource_key in keys:
        config = BUILTIN_RESOURCES[resource_key]
        prior = saved.get(resource_key)
        if prior is not None and (
            config["resource_kind"] == "webhook_route" or prior.get("route_key") == config.get("route_key")
        ):
            continue
        # Re-read repair candidates before merging any operator-maintained fields.
        current = get_workflow_resource(resource_key)
        if current is None:
            upsert_workflow_resource(
                resource_key,
                config,
                source="reviewed-route-repair",
            )
            repaired.append(resource_key)
            continue

        # A fixed Feishu route is a code-owned identity.  Keep all other
        # persisted values intact so this repair cannot overwrite user-owned
        # resource fields.  Webhook route rows retain their existing lifecycle
        # reconciliation semantics and are only recreated when missing.
        if config.get("resource_kind") != "feishu_route":
            continue
        expected_route_key = config.get("route_key")
        if current.get("route_key") == expected_route_key:
            continue
        merged = {
            key: value
            for key, value in current.items()
            if key != "_meta"
        }
        merged["route_key"] = expected_route_key
        upsert_workflow_resource(
            resource_key,
            merged,
            source="reviewed-route-repair",
        )
        repaired.append(resource_key)
    return repaired


def sync_reviewed_phase7_resource_metadata() -> list[str]:
    """Merge reviewed human-readable locators without resetting live IDs."""

    updated: list[str] = []
    reviewed_resources = {
        resource_key: dict(config)
        for resource_key, config in BUILTIN_RESOURCES.items()
    }
    for resource_key, metadata in REVIEWED_RESOURCE_METADATA.items():
        reviewed_resources.setdefault(resource_key, {}).update(metadata)
    for resource_key, reviewed_config in reviewed_resources.items():
        reviewed_metadata = {
            key: reviewed_config[key]
            for key in (
                "sheet_title",
                "table_title",
                "business_purpose",
                "sheet_header_constraints",
                "resource_scope",
            )
            if str(reviewed_config.get(key) or "").strip()
        }
        if not reviewed_metadata:
            continue
        current = get_workflow_resource(resource_key)
        if current is None:
            # Metadata-only contracts describe an existing managed resource;
            # they must not invent a new locator when production has none.
            continue
        merged = {
            key: value
            for key, value in (current or reviewed_config).items()
            if key != "_meta"
        }
        if all(merged.get(key) == value for key, value in reviewed_metadata.items()):
            continue
        merged.update(reviewed_metadata)
        upsert_workflow_resource(
            resource_key,
            merged,
            source="reviewed-metadata-sync",
        )
        updated.append(resource_key)

    # Self-pickup has a reviewed, explicit worksheet in the Daxiang arrival
    # workbook.  Replace the persisted locator for this role at startup so a
    # previous release cannot keep routing it to the split-pending worksheet.
    reviewed_self_pickup_source = BUILTIN_RESOURCES[_SELF_PICKUP_SOURCE_KEY]
    self_pickup_source = get_workflow_resource(_SELF_PICKUP_SOURCE_KEY)
    if self_pickup_source is not None:
        aligned = {
            key: value
            for key, value in self_pickup_source.items()
            if key != "_meta" and key not in _SHEET_LOCATOR_KEYS
        }
        aligned.update(
            {
                key: reviewed_self_pickup_source[key]
                for key in _SHEET_LOCATOR_KEYS
                if key in reviewed_self_pickup_source
            }
        )
        current = {
            key: value
            for key, value in self_pickup_source.items()
            if key != "_meta"
        }
        if current != aligned:
            upsert_workflow_resource(
                _SELF_PICKUP_SOURCE_KEY,
                aligned,
                source="reviewed-self-pickup-source-sync",
            )
            if _SELF_PICKUP_SOURCE_KEY not in updated:
                updated.append(_SELF_PICKUP_SOURCE_KEY)
    return updated
