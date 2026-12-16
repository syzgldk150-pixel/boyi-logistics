"""Offline archive acceptance and release instrumentation."""
import asyncio
import io
import logging
import tarfile

import pytest
from pymysql.connections import Connection

from agent.release_timing import MeasuredConnection, release_phase
from deploy import release_archive as archive


def make_archive(stage, *, extra=None, link=False, omit=False):
    path = stage / archive.ARCHIVE
    with tarfile.open(path, "w:gz") as stream:
        entries = [(f"_manifests/{s}.txt", b"nested/a.py\n") for s in archive.SCOPES]
        entries += [(f"{s}/nested/a.py", s.encode()) for s in archive.SCOPES]
        if omit:
            entries.pop()
        if extra:
            entries.append((extra, b"unlisted"))
        for name, data in entries:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            if link and name == extra:
                member.type = tarfile.SYMTYPE
                member.linkname = "../outside"
                member.size = 0
            stream.addfile(member, io.BytesIO(data))
    return archive.digest(path)


def test_verified_stage_matches_every_manifest(tmp_path):
    archive.unpack(tmp_path, make_archive(tmp_path))
    assert not (tmp_path / archive.ARCHIVE).exists()
    for scope in archive.SCOPES:
        assert (tmp_path / scope / "nested/a.py").read_bytes() == scope.encode()


@pytest.mark.parametrize("extra,link", [
    ("agent/../escape", False), ("/outside", False), ("agent/nested/a.py", False),
    ("agent/nested/b.py", True), ("agent/unknown", False), ("_rollback/tree", False),
    ("agent/.env.local", False), ("shared/fake.pem", False), ("console/credentials.json", False),
])
def test_unknown_duplicate_or_unsafe_members_fail(tmp_path, extra, link):
    with pytest.raises(ValueError):
        archive.unpack(tmp_path, make_archive(tmp_path, extra=extra, link=link))


def test_bad_checksum_missing_member_and_existing_stage(tmp_path):
    checksum = make_archive(tmp_path, omit=True)
    with pytest.raises(ValueError, match="checksum"):
        archive.unpack(tmp_path, "0" * 64)
    assert len(list(tmp_path.iterdir())) == 1
    with pytest.raises(ValueError, match="manifests"):
        archive.unpack(tmp_path, checksum)
    with pytest.raises(ValueError, match="private"):
        archive.unpack(tmp_path, checksum)


def test_phase_query_counts_follow_worker_and_do_not_log_arguments(monkeypatch, caplog):
    monkeypatch.setattr(Connection, "connect", lambda self: None)
    monkeypatch.setattr(Connection, "query", lambda self, sql: 7)
    caplog.set_level(logging.INFO)
    async def run():
        with release_phase("startup") as metrics:
            db = MeasuredConnection()
            assert await asyncio.to_thread(db.query, "sensitive argument") == 7
        db.query("outside context")
        assert metrics.queries == metrics.connections == 1
    asyncio.run(run())
    assert "release_phase=startup status=ok" in caplog.text
    assert "sensitive argument" not in caplog.text
