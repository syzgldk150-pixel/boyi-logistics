"""Both daily-sign ZIPs must ship the shared tracking rules without a host import."""
import ast
from pathlib import Path
from zipfile import ZipFile

import pytest

from service_v2_plugins._shared.build_zip import build_plugin_zip


ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "shared" / "waybill_codes.py"


@pytest.mark.parametrize("plugin_id", ["sync_daily_should_sign_v2", "sync_self_pickup_should_sign_v2"])
def test_tracking_module_is_the_shared_source_in_each_standalone_zip(tmp_path, plugin_id):
    source = ROOT / "agent" / "service_v2_plugins" / plugin_id
    with ZipFile(build_plugin_zip(source, tmp_path / "test.zip")) as archive:
        assert archive.read("manifest.json") == (source / "manifest.json").read_bytes()
        packaged = archive.read("payload/business/tracking_ids.py").decode()
    canonical = RULES.read_text(encoding="utf-8")
    nodes = ast.parse(packaged).body
    assert {node.name for node in nodes if isinstance(node, ast.FunctionDef)} == {
        "_clean_text", "is_receipt_like_tracking", "is_child_like_tracking", "main_tracking_from_scan_code",
    }
    for node in nodes:
        assert ast.get_source_segment(packaged, node) in canonical


def test_absent_shared_identity_rule_blocks_packaging(tmp_path, monkeypatch):
    original = Path.read_text

    def incomplete(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        return text.replace("def is_child_like_tracking(", "def missing_rule(") if path == RULES else text

    monkeypatch.setattr(Path, "read_text", incomplete)
    output = tmp_path / "rejected.zip"
    with pytest.raises(ValueError, match="tracking identity rules changed"):
        build_plugin_zip(ROOT / "agent/service_v2_plugins/sync_daily_should_sign_v2", output)
    assert not output.exists()
