from __future__ import annotations

import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_SCHEMA = (
    PROJECT_ROOT
    / "agent"
    / "extension_sdk"
    / "schemas"
    / "manifest-v2.schema.json"
)


def test_sdk_schema_adds_only_the_optional_closed_module_slot_contract() -> None:
    schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
    contributes = schema["properties"]["contributes"]

    assert contributes["required"] == [
        "console",
        "scheduler",
        "webhook",
        "feishu",
        "events",
        "harness",
    ]
    assert contributes["properties"]["module_slots"] == {
        "type": "array",
        "items": {"$ref": "#/$defs/module_slot_contribution"},
    }

    definition = schema["$defs"]["module_slot_contribution"]
    assert definition["additionalProperties"] is False
    assert definition["required"] == [
        "id",
        "slot",
        "title",
        "service",
        "operation",
        "default_enabled",
    ]
    assert set(definition["properties"]) == set(definition["required"])
    assert definition["properties"]["slot"]["enum"] == [
        "waybill_entry.actions",
        "waybill_entry.validators",
    ]
    assert not {
        "html",
        "javascript",
        "css",
        "dom",
        "endpoint",
        "url",
        "schema",
    } & set(definition["properties"])


def test_page_mount_schema_matches_the_host_and_rejects_untrusted_content():
    import pytest
    from jsonschema import Draft202012Validator

    from shared.page_extensions import PAGE_PATHS, checked_mount

    schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
    assert schema["$defs"]["page_mount"]["properties"]["page"]["enum"] == sorted(PAGE_PATHS)
    validator = Draft202012Validator(schema)
    source = PROJECT_ROOT / "agent/service_v2_plugins/warehouse_tracking_v2/manifest.json"
    manifest = json.loads(source.read_text(encoding="utf-8"))
    validator.validate(manifest)
    console = manifest["contributes"]["console"][0]
    mount = console["mount"]
    for update in (
        {"page": "/warehouse-monitor"}, {"page": "tracking"}, {"kind": "javascript"},
        {"script": "alert(1)"}, {"url": "https://example.org"}, {"view": "automation"},
    ):
        console["mount"] = {**mount, **update}
        assert not validator.is_valid(manifest)
        with pytest.raises(ValueError):
            checked_mount(console["mount"], effect="read", inputs=console["input_schema"], preview=False)
    for effect, preview in (("read", True), ("write", False)):
        with pytest.raises(ValueError, match="confirmation"):
            checked_mount(mount, effect=effect, inputs=console["input_schema"], preview=preview)
