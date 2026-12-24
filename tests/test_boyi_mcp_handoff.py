"""The standalone human handoff stays local even when input text looks like executable markup."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from html.parser import HTMLParser
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

import pytest

from scripts import boyi_mcp_handoff as handoff

DATA = {
    "platform": "ronghui",
    "waybill": {
        "sender_name": "虚构的发货人", "sender_phone": "00000001",
        "receiver_name": "示例收货员", "receiver_phone": "00000002", "receiver_address": "虚构园区一号楼",
        "goods_name_lines": "例品甲\n例品乙", "package_type_lines": "袋\n箱", "quantity_lines": "2\n3",
        "weight_kg": "15.25", "volume_m3": "0.040", "open_date": "2026-01-01",
        "destination_site": "虚构中转站", "delivery_method": "派送", "receipt_required": False,
    },
}


@pytest.fixture
def local_root(monkeypatch):
    work = handoff._ROOT / ".task_tmp"
    work.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=work, prefix="boyi-handoff-test-") as base:
        root = Path(base)
        monkeypatch.setattr(handoff, "_ROOT", root)
        yield root


def invoke(monkeypatch, capsys, data, *args):
    raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
    monkeypatch.setattr(sys, "argv", ["boyi_mcp_handoff", *args])
    result = handoff.main()
    captured = capsys.readouterr()
    return result, captured.out.strip(), captured.err


class Sheet(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.fields = {}
        self.copies = []
        self.active = None
        self.policy = ""
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        attributes = dict(attrs)
        assert not set(attributes).intersection({"href", "src", "action", "onclick"})
        if tag == "textarea":
            assert "readonly" in attributes
            self.active = attributes["id"]
        elif tag == "button":
            assert attributes["type"] == "button"
            self.copies.append(attributes["data-field"])
        elif tag == "meta" and attributes.get("http-equiv") == "Content-Security-Policy":
            self.policy = attributes["content"]

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.active = None

    def handle_data(self, data):
        if self.active:
            self.fields[self.active] = self.fields.get(self.active, "") + data


def test_offline_sheet_escapes_values_and_only_copies_supplied_non_financial_fields(local_root, monkeypatch, capsys):
    injected = '</textarea><script>untrusted()</script><img src="invalid">&'
    entry = {**DATA["waybill"], "receiver_name": injected}
    rc, out, err = invoke(monkeypatch, capsys, {**DATA, "waybill": entry})
    assert rc == 0 and not err and re.fullmatch(r"\.task_tmp/boyi_mcp/handoffs/[0-9a-f]{32}\.html", out)
    file = local_root / out
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700
    document = file.read_text(encoding="utf-8")
    sheet = Sheet(document)
    assert sheet.fields == {**entry, "receipt_required": "否"}
    assert set(sheet.copies) == entry.keys()
    assert sheet.tags.count("script") == 1 and not set(sheet.tags) & {"img", "form", "iframe", "a"}
    assert "最终提交仅限本人" in document and "用完请删除" in document
    assert "default-src 'none'" in sheet.policy and "form-action 'none'" in sheet.policy
    for tag in ("script", "style"):
        content = document.split(f"<{tag}>")[1].split(f"</{tag}>")[0]
        digest = base64.b64encode(hashlib.sha256(content.encode()).digest()).decode()
        assert f"{tag}-src 'sha256-{digest}'" in sheet.policy
    assert "navigator.clipboard.writeText(field.value)" in document and "field.select()" in document


def test_partial_draft_never_populates_unsupplied_values(local_root, monkeypatch, capsys):
    rc, out, err = invoke(monkeypatch, capsys, {"platform": "best", "waybill": {"weight_kg": "0"}})
    assert rc == 0 and not err
    document = (local_root / out).read_text(encoding="utf-8")
    assert "百世录单交接" in document and "待补充" in document
    assert Sheet(document).fields == {"weight_kg": "0"}


@pytest.mark.parametrize("bad", [
    b"{}",
    b'{"platform":"ronghui","platform":"best","waybill":{"receiver_name":"Example"}}',
    b"\x80", b" " * (handoff._LIMIT + 1),
    {**DATA, "execute": True},
    {**DATA, "waybill": {"sender_name": "甲\n乙"}},
    {**DATA, "waybill": {"sender_name": "甲\u202e乙"}},
    {**DATA, "waybill": {}},
    {**DATA, "waybill": {**DATA["waybill"], "cod_amount": "5"}},
    {**DATA, "waybill": {**DATA["waybill"], "payment_method": "现付"}},
    {**DATA, "waybill": {**DATA["waybill"], "quantity_lines": "2"}},
])
def test_bad_or_monetary_inputs_never_write_or_echo(local_root, monkeypatch, capsys, bad):
    rc, out, err = invoke(monkeypatch, capsys, bad)
    assert rc == 2 and not out and "资料无效" in err
    assert "虚构" not in err and "付款" not in err and not list(local_root.iterdir())


def test_refuses_output_argument(local_root, monkeypatch, capsys):
    rc, out, err = invoke(monkeypatch, capsys, DATA, "../outside.html")
    assert rc == 2 and not out and "outside" not in err and not list(local_root.iterdir())


@pytest.mark.parametrize("part", (".task_tmp", ".task_tmp/boyi_mcp", ".task_tmp/boyi_mcp/handoffs"))
def test_refuses_symlinks_even_when_target_is_owned(local_root, monkeypatch, capsys, part):
    target = local_root / "elsewhere"
    target.mkdir(mode=0o700)
    link = local_root / part
    link.parent.mkdir(exist_ok=True, parents=True)
    link.symlink_to(target, target_is_directory=True)
    rc, out, err = invoke(monkeypatch, capsys, DATA)
    assert rc == 1 and not out and "虚构" not in err and not list(target.iterdir())


def test_never_overwrites_a_sheet_or_weakens_directory_permissions(local_root, monkeypatch, capsys):
    fixed = handoff.uuid4()
    monkeypatch.setattr(handoff, "uuid4", lambda: fixed)
    rc, out, err = invoke(monkeypatch, capsys, DATA)
    assert rc == 0 and not err
    path = local_root / out
    first = path.read_bytes()
    rc, out, err = invoke(monkeypatch, capsys, {**DATA, "platform": "yunda"})
    assert rc == 1 and not out and path.read_bytes() == first
    path.parent.chmod(0o755)
    with pytest.raises(OSError, match="目录权限"):
        handoff._save("sample")


def test_failed_write_removes_only_the_new_sheet(local_root, monkeypatch, capsys):
    def fail(_):
        raise OSError("虚构详情")

    monkeypatch.setattr(os, "fsync", fail)
    rc, out, err = invoke(monkeypatch, capsys, DATA)
    assert rc == 1 and not out and "虚构" not in err
    assert not list((local_root / handoff._OUTPUT).iterdir())


def test_local_mcp_sheet_requires_non_monetary_input_and_masks_response(local_root):
    from scripts import boyi_mcp_local as local

    with pytest.raises(ValueError):
        local.execute("create_local_handoff", {"platform": "best", "waybill": {"price": "1"}})
    result = local.execute("create_local_handoff", {"platform": "best", "waybill": {"goods_name_lines": "虚构包装箱"}})
    assert result["executed"] is False and result["local_file_created"]
    assert "虚构包装箱" not in str(result)
    path = Path(result["path"])
    assert path.is_relative_to(local_root)
    assert "虚构包装箱" in path.read_text(encoding="utf-8")
