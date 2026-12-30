"""Offline tests. No actual publisher, credentials, channels or service manager."""
from __future__ import annotations

from contextlib import closing
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from deploy.slots import cli, host
from deploy.slots.coordinator import Coordinator, atomic_json, manifest, read_json
from deploy.v4 import transport
from scripts import summarize_release_timings as timings
from scripts import wechat_inbox_diagnosis as diagnosis
from shared.release_slot import ReleaseBlocked, SlotIdentity


def _database(path, schema):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(schema)
    path.chmod(0o600)


@pytest.fixture
def state(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path / "gateway").mkdir(mode=0o700)
    _database(tmp_path / "gateway/inbox.sqlite3", """
        CREATE TABLE channel(singleton,protocol,failed,busy);
        INSERT INTO channel VALUES (1,1,1,0);
        CREATE TABLE deliveries(phase,body);
        INSERT INTO deliveries VALUES ('waiting','private'),('claimed','private'),('unknown','private'),('done',NULL);
    """)
    return tmp_path


def test_sticky_failure_is_separate_from_receipts_and_never_modified(state, monkeypatch, capsys):
    receipt = state / "delivery.sqlite3"
    _database(receipt, "CREATE TABLE receipts(done); INSERT INTO receipts VALUES (0),(0),(1);")
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in state.rglob("*") if p.is_file()}
    monkeypatch.setattr(diagnosis, "ROOT", state)
    assert diagnosis.main() == 1
    output = capsys.readouterr().out
    assert "private" not in output
    row = json.loads(output)
    assert row["failed_flag"] == 1 and row["busy_flag"] == 0 and row["waiting"] == 1
    assert row["claimed"] == row["unknown"] == 1
    assert row["wechat_inbox_unverified"] == 3 and row["outstanding_receipts"] == 2
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in state.rglob("*") if p.is_file()} == before


def test_no_receipt_file_is_not_proof_of_zero_deliveries(state, monkeypatch):
    with closing(sqlite3.connect(state / "gateway/inbox.sqlite3")) as db:
        db.executescript("DELETE FROM deliveries; UPDATE channel SET failed=0;")
    monkeypatch.setattr(diagnosis, "ROOT", state)
    report = diagnosis.diagnose(state)
    assert report["outstanding_receipts"] is None and not report["receipt_journal_present"]
    assert diagnosis.main() == 1 and not (state / "delivery.sqlite3").exists()
    _database(state / "delivery.sqlite3", "CREATE TABLE receipts(done);")
    assert diagnosis.main() == 0


@pytest.mark.parametrize("fault", ["absent", "symlink", "public", "bad_protocol", "journal", "corrupt", "invalid_flag"])
def test_unsafe_or_incomplete_diagnostic_is_unavailable(state, monkeypatch, capsys, fault):
    inbox = state / "gateway/inbox.sqlite3"
    if fault == "absent":
        inbox.unlink()
    elif fault == "symlink":
        (state / "delivery.sqlite3").symlink_to(inbox)
    elif fault == "public":
        inbox.chmod(0o644)
    elif fault == "journal":
        Path(str(inbox) + "-journal").touch()
    elif fault == "corrupt":
        inbox.write_bytes(b"truncated")
    else:
        with closing(sqlite3.connect(inbox)) as db:
            db.executescript("UPDATE channel SET " + ("protocol=0" if fault == "bad_protocol" else "busy=-1"))
    monkeypatch.setattr(diagnosis, "ROOT", state)
    assert diagnosis.main() == 2
    assert json.loads(capsys.readouterr().out) == {"diagnosis": "unavailable"}


def test_post_release_stats_separate_modes_unknown_and_trials_and_use_real_bytes():
    record = dict(operation="publish", mode="normal", effective_strategy="bluegreen", target="auto",
                  completed_targets=["console"], outcome="success", total_ms=3200,
                  builder=dict(input_kind="delta"), archive_bytes=25000,
                  timings=[dict(phase="builder_upload", elapsed_ms=210, bytes=510)])
    rows = [json.dumps(dict(record, at=i, total_ms=i * 10)) for i in range(1, 21)]
    rows.extend([rows[-1], json.dumps(dict(record, mode="emergency")),
                 json.dumps(dict(record, operation="transport-trial", mode="trial", completed_targets=[])),
                 json.dumps(dict(record, mode="normal", outcome="failed", selected_targets=["agent"], completed_targets=[])),
                 json.dumps(dict(total_ms=12, timings=[dict(phase="sync_scope:agent", elapsed_ms=1)]))])
    summary = timings.summarize(rows)
    assert (summary["unique"], summary["duplicates"]) == (24, 1)
    groups = {(r["mode"], r["scope"]): r["metrics"] for r in summary["groups"]}
    normal = groups["normal", "console"]
    assert normal["total_ms"] == {"n": 20, "min": 10, "median": 105, "max": 200, "p95": 190}
    assert normal["builder_upload_bytes"]["median"] == 510
    assert groups["emergency", "console"]["total_ms"]["p95"] is None
    assert groups["unknown", "agent"]["total_ms"]["median"] == 12
    assert groups["trial", "unknown"]["total_ms"]["n"] == 1
    assert groups["normal", "agent"]["total_ms"]["n"] == 1


def test_memory_continues_observing_after_low_watermark(monkeypatch):
    platform = host.Host(None, None, None)
    readings = iter([1025, 349, 290, 800])
    monkeypatch.setattr(host._PagingWatch, "observe", lambda self: None)
    monkeypatch.setattr(Path, "read_text", lambda p: f"MemAvailable: {next(readings)*1024} kB\n"
                        "SwapTotal: 128 kB\nSwapFree: 96 kB\n")
    with platform.watch_memory():
        platform._sample_memory()
        platform._sample_memory()
    assert platform.minimum_mib == 290
    assert platform.memory_stats == dict(start_mib=1025, end_mib=800, swap_max_kib=32, samples=4)
    with pytest.raises(ReleaseBlocked, match="insufficient_memory"):
        platform.check_resources(start=False)


def test_unavailable_memory_is_blocking_and_missing_pss_not_zero(monkeypatch):
    platform = host.Host(None, None, None)
    monkeypatch.setattr(Path, "read_text", lambda p: "")
    with platform.watch_memory():
        platform.observe_slot_memory(SimpleNamespace(service="console", slot="B"), os.getpid())
    assert platform.low_memory.is_set() and platform.minimum_mib is None
    assert platform.memory_stats == {"sampling_error": 1}


@pytest.mark.parametrize("fault", [False, True])
def test_builder_validates_the_copied_payload_before_starting_worker(tmp_path, monkeypatch, fault):
    data = b"sample" * 200000
    (tmp_path / "source.gz").write_bytes(data)
    monkeypatch.setattr(transport, "workspace", lambda job: tmp_path)
    cfg = dict(source="0" * 64 if fault else hashlib.sha256(data).hexdigest(),
               count=1, tar=hashlib.sha256(data).hexdigest())

    def mock_build(cmd, stdin, stdout, **kwargs):
        assert stdin.read() == data
        stdout.write(gzip.compress(data))
        return SimpleNamespace(returncode=0)

    worker = Mock(side_effect=mock_build)
    monkeypatch.setattr(transport.sp, "run", worker)
    if fault:
        with pytest.raises(ValueError, match="source checksum"):
            transport.build("sample", cfg, "")
        worker.assert_not_called()
    else:
        response = transport.build("sample", cfg, "")
        assert response["sha"] == transport.digest(tmp_path / "release.gz")
        worker.assert_called_once()


def test_receive_and_checksum_durations_are_children_of_the_transfer(tmp_path, monkeypatch):
    raw = b"test"
    payload = gzip.compress(raw)
    source = io.BytesIO(payload)
    listener, conn = MagicMock(), MagicMock()
    listener.__enter__.return_value = listener
    listener.getsockname.return_value = ("127.0.0.1", 50001)
    listener.accept.return_value = (conn, ("127.0.0.2", 50002))
    conn.recv.side_effect = source.read
    monkeypatch.setattr(transport.socket, "socket", lambda *args: listener)
    monkeypatch.setattr(transport, "DEPLOY", tmp_path.parent)
    monkeypatch.setattr(transport, "clock", lambda: 0)
    samples = iter([1, 1.125, 1.170])
    monkeypatch.setattr(transport.time, "monotonic", lambda: next(samples))
    reply = transport.receive(tmp_path, dict(size=len(payload), sha=hashlib.sha256(payload).hexdigest(),
                                             tar=hashlib.sha256(raw).hexdigest()),
                              dict(a="127.0.0.1", b="127.0.0.2"))
    assert (reply["receive_ms"], reply["verify_ms"], reply["transfer_ms"]) == (125, 45, 170)
    conn.sendall.assert_called_once_with(b"Y")


def test_repeated_target_phases_cannot_inflate_the_release_sample_count():
    rows = [json.dumps(dict(at=i, total_ms=100, completed_targets=["console", "agent"],
                            timings=[dict(phase="upload", elapsed_ms=12, bytes=600),
                                     dict(phase="upload", elapsed_ms=15, bytes=600)])) for i in range(11)]
    [group] = timings.summarize(rows)["groups"]
    assert group["metrics"]["upload_ms"]["n"] == 11
    assert group["metrics"]["upload_ms"]["p95"] is None
    assert group["metrics"]["upload_ms"]["median"] == 27
    assert group["metrics"]["upload_bytes"]["median"] == 1200


def test_partial_maintenance_failure_remains_a_two_target_attempt():
    row = dict(total_ms=600, selected_targets=["agent", "console"], completed_targets=["agent"],
               operation="publish", effective_strategy="maintenance", outcome="failed",
               timings=[{"phase": "upload", "elapsed_ms": 80, "bytes": 7500},
                        {"phase": "upload", "elapsed_ms": 50}])
    [group] = timings.summarize([json.dumps(row)])["groups"]
    assert group["scope"] == "agent+console"
    assert group["metrics"]["upload_ms"]["median"] == 130
    assert group["metrics"]["upload_bytes"]["median"] == 7500



@pytest.mark.parametrize("second", [False, True])
def test_memory_is_rechecked_immediately_before_each_candidate(tmp_path, monkeypatch, second):
    platform = Mock(spec=host.Host)
    manager = Coordinator(tmp_path, platform)
    slots = {key: SlotIdentity(key, "A", "a" * 40, "active", tmp_path, 1)
             for key in ("agent", "console")}
    atomic_json(manager.registry, manifest(slots))

    def inspect(target, state, **kwargs):
        manager.status[target.address] = dict(boot="simulated", state=state, accepting=state == "active",
                                              waiting=0, blockers={})

    monkeypatch.setattr(manager, "_inspect", inspect)
    # Initial check, then immediately before first start, after first warmup,
    # and immediately before the second start.
    readings = iter([1100, 850, 355, 349] if second else [1100, 849])

    def check_resources(*, start, scope=None):
        if start:
            assert scope == "shared"
        host.check_budget(next(readings), 6 * 1024**3, start=start, scope=scope)

    platform.check_resources.side_effect = check_resources
    platform.independent_snapshot.return_value = "1" * 64
    with pytest.raises(ReleaseBlocked, match="insufficient_memory"):
        manager.run("b" * 40, "shared")
    platform.independent_snapshot.assert_called_once()
    assert platform.prepare.call_count == 1
    assert platform.start.call_count == platform.stop.call_count == int(second)
    assert manager.current() == slots
    record = read_json(manager.journal)
    assert record["phase"] == "aborted"
    assert record["started"] == (["agent"] if second else [])
    platform.route.assert_not_called()


@pytest.mark.parametrize("last_mib", [350, 349, None])
def test_final_pressure_preserves_committed_registry_and_reports_failed_budget(tmp_path, monkeypatch, capsys, last_mib):
    platform = host.Host(None, None, None)
    manager = Coordinator(tmp_path, platform)
    monkeypatch.setattr(platform, "check_infrastructure", lambda: None)
    old = {s: dict(service=s, slot="A", sha="a" * 40, epoch=1) for s in ("agent", "console")}
    new = {s: dict(service=s, slot="B", sha="b" * 40, epoch=2) for s in old}
    record = dict(phase="complete", scope="shared", epoch=2, old=old, new=new, handover_ms=8)
    atomic_json(manager.previous, old)
    atomic_json(manager.registry, new)
    atomic_json(manager.journal, record)
    monkeypatch.setattr(manager, "run", Mock(return_value=record))
    values = iter([1100, last_mib])
    monkeypatch.setattr(host._PagingWatch, "observe", lambda self: None)

    def reading(path):
        value = next(values)
        return "" if value is None else f"MemAvailable: {value * 1024} kB\n"

    monkeypatch.setattr(Path, "read_text", reading)
    cli.execute(SimpleNamespace(operation="publish", scope="shared", sha="b" * 40), manager)
    lines = capsys.readouterr().out.splitlines()
    assert ("slot_memory_acceptance=failed" in lines) == (last_mib != 350)
    assert "slot_transaction=complete" in lines
    assert "release_timing phase=handover elapsed_ms=8" in lines
    assert any(line.startswith("slot_registry=") for line in lines)
    manager.run.assert_called_once()


def test_handover_coverage_discloses_unmeasured_recovery_and_excludes_partial_percentile():
    sample = dict(operation="publish", mode="normal", effective_strategy="bluegreen",
                  total_ms=3200, completed_targets=["agent"], outcome="success")
    rows = [json.dumps(dict(sample, at=i, timings=[dict(phase="handover", elapsed_ms=110)])) for i in range(20)]
    [complete] = timings.summarize(rows)["groups"]
    assert complete["missing_handover_samples"] == 0
    assert complete["metrics"]["handover_ms"]["p95"] == 110
    rows.extend([json.dumps(dict(sample, at=21, timings=[])),
                 json.dumps(dict(sample, at=22, timings=[], outcome="completed-memory-warning")),
                 json.dumps(dict(sample, at=23, timings=[], operation="resolve", outcome="restored"))])
    groups = {r["outcome"]: r for r in timings.summarize(rows)["groups"]}
    assert set(groups) == {"success", "completed-memory-warning", "restored"}
    assert groups["success"]["missing_handover_samples"] == 1
    assert groups["success"]["metrics"]["handover_ms"]["n"] == 20
    assert groups["success"]["metrics"]["handover_ms"]["p95"] is None
    assert "missing_handover_samples" not in groups["restored"]
