"""Isolated build, verified forwarding, clock and cache failure paths."""
import gzip
import hashlib
import io
from pathlib import Path
import socket
import tarfile
from unittest.mock import patch

import pytest

from deploy import release_archive
from deploy.slots import host
from deploy.v4 import builder, transport
from shared.release_slot import ReleaseBlocked


def make(path, pairs):
    with tarfile.open(path, "w:gz") as archive:
        for name, data in pairs:
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))


def test_incremental_builder_keeps_exact_bytes_and_rejects_missing_cache(tmp_path, monkeypatch):
    block = b"synthetic" * 2048
    old, new = tmp_path / "basis.gz", tmp_path / "new.gz"
    make(old, [("old", block), ("deleted", b"test")])
    make(new, [("renamed", block), ("added", b"A" * 65537), ("tiny", b"sample")])
    monkeypatch.setattr(transport, "CACHE", tmp_path)
    real_stat = Path.stat

    def owners(p, *args, **kwargs):
        record = real_stat(p, *args, **kwargs)
        if p == old:
            from types import SimpleNamespace
            return SimpleNamespace(st_uid=0, st_mode=record.st_mode, st_size=record.st_size)
        return record

    pinned = tmp_path / "job"
    pinned.mkdir()
    with patch.object(Path, "stat", owners):
        have = set(transport.previous(pinned))
    assert have == {hashlib.sha256(block).hexdigest()}
    delta = tmp_path / "delta.gz"
    builder.make_delta(new, have, delta)
    rebuilt = tmp_path / "rebuilt.gz"
    with old.open("rb") as basis, delta.open("rb") as data:
        builder.restore_delta(basis, data, rebuilt)
    assert gzip.decompress(rebuilt.read_bytes()) == gzip.decompress(new.read_bytes())
    make(new, [("changed", b"other" * 400)])
    with new.open("rb") as wrong, delta.open("rb") as data, pytest.raises(ValueError, match="missing basis"):
        builder.restore_delta(wrong, data, tmp_path / "bad.gz")


@pytest.mark.parametrize("fault", ["", "extra", "short", "wrong-sha", "wrong-tar", "oversized"])
def test_b_is_not_the_authority_for_tar_bytes(fault, tmp_path):
    raw = b"synthetic sample"
    data = gzip.compress(raw)
    cfg = dict(sha=hashlib.sha256(data).hexdigest(), size=len(data), tar=hashlib.sha256(raw).hexdigest())
    if fault == "wrong-sha":
        cfg["sha"] = "0" * 64
    if fault == "wrong-tar":
        cfg["tar"] = "f" * 64
    if fault == "oversized":
        cfg["size"] = transport.MAX_BYTES + 1
    sender, receiver = socket.socketpair()
    with sender, receiver:
        sender.sendall({"extra": data + b"!", "short": data[:-2]}.get(fault, data))
        sender.shutdown(socket.SHUT_WR)
        if fault:
            with pytest.raises(ValueError):
                transport.receive_stream(receiver, tmp_path / "test", cfg)
        else:
            transport.receive_stream(receiver, tmp_path / "test", cfg)
            assert (tmp_path / "test").read_bytes() == data


def test_publish_stage_unpacks_the_recompressed_archive(tmp_path, monkeypatch):
    source = tmp_path / "local.gz"
    entries = [(f"_manifests/{s}.txt", b"sample.py\n") for s in release_archive.SCOPES]
    entries.extend((f"{s}/sample.py", s.encode()) for s in release_archive.SCOPES)
    make(source, entries)
    raw = gzip.decompress(source.read_bytes())
    data = gzip.compress(raw, compresslevel=1, mtime=0)
    stage = tmp_path / "release-aaaaaaaaaaaa-20261219120000"
    stage.mkdir(mode=0o700)
    cfg = dict(op="receive", stage=str(stage), job="a" * 32, ips={"a": "local-a", "b": "local-b"},
               sha=hashlib.sha256(data).hexdigest(), size=len(data), tar=hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(transport, "DEPLOY", tmp_path)
    monkeypatch.setattr(transport, "identity", lambda side, ips: 0)
    monkeypatch.setattr(transport, "capacity", lambda side: None)
    monkeypatch.setattr(transport, "clock", lambda: 0)
    monkeypatch.setattr(transport.os, "umask", lambda mode: None)

    sender, receiver = socket.socketpair()
    with sender, receiver, patch.object(socket, "socket") as listener:
        server = listener.return_value.__enter__.return_value
        server.getsockname.return_value = ("local-a", 40000)
        server.accept.return_value = (receiver, ("local-b", 40001))
        sender.settimeout(2)
        sender.sendall(data)
        sender.shutdown(socket.SHUT_WR)
        assert transport.execute(cfg)["verified"] == cfg["tar"]
        assert sender.recv(1) == b"Y"
    assert [p.name for p in stage.iterdir()] == [release_archive.ARCHIVE]
    with pytest.raises(ValueError, match="checksum"):
        release_archive.unpack(stage, release_archive.digest(source))
    release_archive.unpack(stage, cfg["sha"])
    for scope in release_archive.SCOPES:
        assert (stage / scope / "sample.py").read_bytes() == scope.encode()


def test_dynamic_worker_has_no_network_or_privileged_service_access():
    args = transport.worker_command()
    for option in ("DynamicUser=yes", "PrivateNetwork=yes", "IPAddressDeny=any", "ProtectHome=yes",
                   "CapabilityBoundingSet=", "MemoryMax=384M", "CPUQuota=65%", "RuntimeMaxSec=120"):
        assert "--property=" + option in args


@pytest.mark.parametrize("synced,offset,ok", [("yes", "0.0001", True), ("yes", "45157", False),
                                            ("yes", "0.999", False), ("no", "0", False),
                                            ("yes", "NaN", False), ("yes", "invalid", False)])
def test_clock_blocks_before_any_activation(monkeypatch, synced, offset, ok):
    evidence = (f"System time : {offset} seconds slow\nRoot delay : 0.050 seconds\n"
                "Root dispersion : 0.005 seconds\nLeap status : Normal\nStratum : 3")
    monkeypatch.setattr(transport, "run", lambda *argv: synced if argv[0] == "timedatectl" else evidence)
    if ok:
        host.Host.check_clock()
    else:
        with pytest.raises(ReleaseBlocked, match="clock_not_verified"):
            host.Host.check_clock()


def test_wrong_job_id_never_selects_another_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(transport, "CACHE", tmp_path)
    with pytest.raises(ValueError, match="bad job"):
        transport.workspace("../unrelated")


def test_gateway_units_are_offline_only_and_revision_bound(tmp_path):
    from deploy.slots import provision
    code = tmp_path / ("b" * 40)
    code.mkdir()
    (code / "agent").symlink_to(Path(__file__).resolve().parents[1] / "agent")
    kit = tmp_path / "kit"
    kit.mkdir()
    venv = provision.HOME / ".boyi-venvs" / ("runtime-deps-" + "a" * 64)
    provision.gateway_kit(code, venv, kit)
    assert [p.name for p in kit.iterdir()] == ["optional-gateways"]
    for kind in ("feishu", "wechat"):
        folder = kit / "optional-gateways"
        text = (folder / f"boyi-{kind}-gateway.service").read_text()
        assert f"/gateways/{kind}/{code.name}/agent" in text and f"{venv}/bin/python" in text
        assert "/releases/" not in text
        assert "User=boyce" in text and "@SHA@" not in text and "@VENV@" not in text
        assert f"BOYI_{kind.upper()}_GATEWAY=1" in (folder / f"{kind}.conf").read_text()
    with pytest.raises(ReleaseBlocked, match="invalid_gateway_venv"):
        provision.gateway_kit(code, tmp_path / "wrong", kit)
