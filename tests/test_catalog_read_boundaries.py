"""The display optimizations may not change policy validation or instance ownership."""
from collections import UserDict
from datetime import datetime, timezone
import json

import pytest

from agent.automation_plugins.runtime_repository import _version_from_row
from shared.automation_project_authorization import (
    AutomationProjectContractError,
    _assert_privacy_safe_fragment,
)


@pytest.mark.parametrize("leaf", [None, False, True, "中文", "code", 0, 1.5, -10, 10 ** 50])
def test_nested_native_json_leaves_are_accepted(leaf):
    json.dumps(leaf, allow_nan=False)
    assert _assert_privacy_safe_fragment(UserDict({"items": [{"entry": leaf}]})) is None


@pytest.mark.parametrize("leaf", [float("inf"), -float("inf"), float("nan"), object(), {1}, b"x"])
def test_json_rejections_are_never_coerced(leaf):
    with pytest.raises((ValueError, TypeError)):
        json.dumps(leaf, allow_nan=False)
    with pytest.raises(AutomationProjectContractError, match="PLUGIN_CONTRACT_FRAGMENT_INVALID"):
        _assert_privacy_safe_fragment({"nested": [{"value": leaf}]})


def test_oversized_integer_uses_interpreter_json_limit():
    large = 10 ** 5000
    try:
        json.dumps(large, allow_nan=False)
    except ValueError:
        with pytest.raises(AutomationProjectContractError, match="PLUGIN_CONTRACT_FRAGMENT_INVALID"):
            _assert_privacy_safe_fragment({"nested": [large]})
    else:
        _assert_privacy_safe_fragment({"nested": [large]})


@pytest.mark.parametrize("key", [
    "X-Password", "mySecret", "AgentToken", "cookieJar", "Credentials",
    "AUTHORIZATION", "api-key-name", "APIKEY", "nested_secret_info",
])
def test_sensitive_key_detection_still_covers_all_nested_fields(key):
    data = UserDict({"allowed": [None, "safe", {"entry": True}, UserDict({key: None})]})
    with pytest.raises(AutomationProjectContractError, match="PLUGIN_CONTRACT_FRAGMENT_SENSITIVE"):
        _assert_privacy_safe_fragment(data)


def test_immutable_package_cache_cannot_share_mutable_version_data():
    row = {
        "plugin_id": "example", "version": "1.0.0", "state": "INSTALLED",
        "runtime_model": "SERVICE_V2", "plugin_api": "2.0.0", "trust_source": "super_admin_upload",
        "manifest_json": {"runtime": {"commands": ["load"]}},
        "installed_at": datetime.now(timezone.utc), "install_root": "/test",
        "install_root_metadata_json": {"install_root": "/test", "nested": {"ids": ["sample"]}},
    }
    first = _version_from_row(row)
    second = _version_from_row(row)
    first.manifest["runtime"]["commands"].clear()
    first.install_metadata["nested"]["ids"].append("extra")
    assert second.manifest["runtime"]["commands"] == ["load"]
    assert second.install_metadata["nested"]["ids"] == ["sample"]
    assert _version_from_row(row) == second


@pytest.mark.parametrize("key", ["x-password", "API-Key", "appSecret", "cookieJar", "CREDENTIALS", "Authorization"])
def test_generation_guard_still_checks_nested_mappings_and_tuples(key):
    from shared.automation_plugin_repository import _reject_sensitive_generation_metadata

    fragment = {"fields": (None, 1, "label", False, UserDict({"items": [{key: 0}]}))}
    with pytest.raises(ValueError, match=r"execution_metadata.fields\[4\].items\[0\] contains credential material"):
        _reject_sensitive_generation_metadata(fragment)


def test_json_policy_normalization_preserves_types_and_order():
    from decimal import Decimal
    from enum import Enum
    from shared.automation_project_authorization import _canonical_json

    class Phase(str, Enum):
        RUN = "run"

    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    values = {"z": [3, None, 0.25, True], "a": {"y": Decimal("1.20"), "x": Phase.RUN},
              "b": UserDict({2: "two", 1: stamp})}
    expected = '{"a":{"x":"run","y":"1.20"},"b":{"1":"2026-01-01T00:00:00+00:00","2":"two"},"z":[3,null,0.25,true]}'
    assert _canonical_json(values) == _canonical_json(dict(reversed(list(values.items())))) == expected
    with pytest.raises(ValueError):
        _canonical_json({"n": float("nan")})
    with pytest.raises(TypeError):
        _canonical_json({"date": datetime(2026, 1, 1)})
