"""Local journal, hand-confirmed evidence and read-only interval coverage."""

from __future__ import annotations

import json
import sqlite3
from copy import deepcopy

import pytest

from devices.warehouse.__main__ import main
from devices.warehouse.calibration import Site
from devices.warehouse.coverage import coverage
from devices.warehouse.events import (
    append,
    checkpoint,
    confirm,
    get_checkpoint,
    journal,
    query_events,
    read_only,
    stamp,
    trim_thumbnails,
    validate,
)
from devices.warehouse.report import render_report


@pytest.mark.parametrize(
    "changes",
    [
        {"camera": True},
        {"camera": 8},
        {"association": "piece"},
        {"association": "guess"},
        {"observed_at": "2026-01-01T00:00:00"},
        {"pallet_id": "../invalid"},
        {"evidence_ref": "https://invalid.example"},
        {"zone_candidates": ["a"] * 2},
        {"zone_candidates": ["x" * 41]},
        {"zone_candidates": [str(i) for i in range(9)]},
        {"note": "private"},
        {"photo": "photo"},
        {"event_id": "x" * 129},
        {"code": "DEMO001"},
        {"association": "pallet", "code": "DEMO001"},
        {"kind": "gap", "association": "unknown"},
    ],
)
def test_closed_wire_format_and_conservative_identity(event, changes):
    with pytest.raises(ValueError):
        validate(dict(event, **changes))


def test_database_private_idempotent_bounded_and_atomic(tmp_path, event):
    path = tmp_path / "events.sqlite"
    with journal(path) as db:
        assert not path.stat().st_mode & 0o077
        with db:
            assert append(db, event, local={"private": True}, jpeg=b"first")
            assert not append(db, event)
        with pytest.raises(ValueError), db:
            checkpoint(db, "clip", {"offset": 31})
            append(db, dict(event, kind="move"))
        assert get_checkpoint(db, "clip") is None
        with db:
            append(db, dict(event, event_id="second", evidence_ref="other"), jpeg=b"second")
            trim_thumbnails(db, 1)
        assert db.execute("SELECT jpeg FROM samples").fetchall() == [(b"second",)]
    with read_only(path) as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 2
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM events")
    page = query_events(path, limit=1)
    assert page["has_more"] and "private" not in str(page)
    assert query_events(path, after=page["next_cursor"])["events"][0]["event_id"] == "second"
    assert query_events(path, since="2025-12-31T19:00:02Z")["events"] == []
    with pytest.raises(ValueError):
        query_events(path, after=-1)
    with pytest.raises(ValueError):
        query_events(path, since="2026-01-01T00:00:00+00:00", until="2025-01-01T00:00:00+00:00")
    assert stamp("2025-12-31T19:00:01Z") == "2026-01-01T03:00:01.000+08:00"


def test_refuses_foreign_database_and_symlink(tmp_path):
    foreign = tmp_path / "foreign.sqlite"
    db = sqlite3.connect(foreign)
    db.execute("CREATE TABLE unrelated (v TEXT)")
    db.close()
    foreign.chmod(0o600)
    before = foreign.read_bytes()
    with pytest.raises(ValueError), journal(foreign):
        pass
    assert foreign.read_bytes() == before
    link = tmp_path / "link"
    link.symlink_to(foreign)
    with pytest.raises(ValueError), journal(link):
        pass
    assert foreign.read_bytes() == before


def test_per_piece_pallet_relocation_split_and_load_require_independent_evidence(tmp_path, event):
    path = tmp_path / "db"
    with journal(path) as db, db:
        for i, kind in enumerate(["drop", "relocate", "split", "load"]):
            append(
                db,
                dict(
                    event,
                    event_id=f"frame{i}",
                    kind=kind,
                    observed_at=f"2026-01-01T03:00:0{i}+08:00",
                    evidence_ref=f"ref{i}",
                ),
            )
        with pytest.raises(ValueError):
            confirm(db, "frame0", code="DEMO001", pallet_id="p1")
        for code in ["DEMO001", "DEMO002"]:
            first = confirm(db, "frame0", code=code, pallet_id="p1", verified=True)
            assert confirm(db, "frame0", code=code, pallet_id="p1", verified=True) == first
            with pytest.raises(ValueError):
                confirm(db, "frame0", code=code, pallet_id="other", verified=True)
            with pytest.raises(ValueError):
                confirm(db, first, code="DEMO999", verified=True)
        for i in [1, 2]:
            confirm(db, f"frame{i}", code="DEMO001", pallet_id="p1", verified=True)
        confirm(db, "frame3", code="DEMO001", verified=True)
        missing = dict(event, event_id="missing", association="unknown", kind="gap", zone_candidates=[])
        missing.pop("evidence_ref")
        append(db, missing)
        with pytest.raises(ValueError):
            confirm(db, "missing", code="DEMO001", verified=True)
    events = query_events(path, code="DEMO001")["events"]
    assert [x["kind"] for x in events] == ["drop", "relocate", "split", "load"]
    assert [x["pallet_id"] for x in events] == ["p1", "p1", "p1", None]
    assert [x["kind"] for x in query_events(path, code="DEMO002")["events"]] == ["drop"]
    assert query_events(path, code="DEMO010")["events"] == []


def test_report_does_not_export_raw_code_or_execute_names(tmp_path, event, site):
    database, output = tmp_path / "events.sqlite", tmp_path / "report.html"
    doc = deepcopy(site.document)
    doc["cameras"][0]["label"] = "<img onerror=alert(1)>"
    unsafe_site = Site.parse(doc)
    with journal(database) as db, db:
        append(db, event, local={"notes": "private_operator_memo"})
        original = confirm(db, event["event_id"], code="DEMO001", verified=True)
    result = render_report(unsafe_site, output, database=database, evidence=original)
    assert result["observations"] == 2
    html = output.read_text()
    assert "DEMO001" not in html and "private_operator_memo" not in html
    assert "<img onerror=alert(1)>" not in html and "\\u003cimg" in html
    assert "default-src 'none'" in html and "{{WAREHOUSE_VIEW_DATA}}" not in html
    with pytest.raises(FileExistsError):
        render_report(site, output, database=database)
    with pytest.raises(ValueError):
        render_report(site, tmp_path / "bad.html", database=database, evidence="unknown")
    with pytest.raises(ValueError):
        render_report(site, tmp_path / "bad.html", evidence="ref")


def test_report_rejects_image_escape(tmp_path, site):
    root = tmp_path / "case"
    root.mkdir()
    (tmp_path / "outside.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    study = root / "index.json"
    study.write_text(
        json.dumps({"cameras": [{"camera": 1, "image": "../outside.jpg"}], "landmarks": [], "note": "", "cases": []})
    )
    with pytest.raises(ValueError):
        render_report(site, tmp_path / "report.html", study=study)


def test_cli_hidden_input_and_private_metadata_export(tmp_path, event, capsys, monkeypatch):
    import io

    path = tmp_path / "events.sqlite"
    with journal(path) as db, db:
        append(db, event, local={"image": "not_exported"})
    monkeypatch.setattr("sys.stdin", io.StringIO("DEMO001\n"))
    assert main(["confirm", "--database", str(path), "--event", event["event_id"], "--verified"]) == 0
    result = capsys.readouterr()
    assert "DEMO001" not in result.out + result.err
    target = tmp_path / "out.json"
    assert main(["export", "--database", str(path), "--output", str(target)]) == 0
    assert not target.stat().st_mode & 0o077
    data = json.loads(target.read_text())
    assert set(data) == {"schema_version", "events"}
    assert len(data["events"]) == 2
    assert data["events"][1]["code"] == "DEMO001"
    assert "not_exported" not in target.read_text()
    assert main(["export", "--database", str(path), "--output", str(target)]) == 2
    result = capsys.readouterr()
    assert "DEMO001" not in result.out + result.err


def test_motion_index_read_only_preserves_missing_coverage(tmp_path):
    index = tmp_path / "coverage.sqlite"
    db = sqlite3.connect(index)
    with db:
        db.execute("CREATE TABLE periods(channel INTEGER,kind TEXT,start TEXT,end TEXT,area TEXT)")
        db.executemany(
            "INSERT INTO periods VALUES(?,?,?,?,?)",
            [
                (1, "coverage", "2026-01-01 00:00:00", "2026-01-01 00:00:20", ""),
                (1, "coverage", "2026-01-01 00:00:25", "2026-01-01 00:00:30", ""),
                (1, "coverage", "2026-01-01 00:00:44", "2026-01-01 00:00:59", ""),
                (1, "motion", "2026-01-01 00:00:51", "2026-01-01 00:01:07", "模拟区域"),
            ],
        )
    db.close()
    before = index.read_bytes()
    report = coverage(index, "2026-01-01T00:00:00+08:00", "2026-01-01T00:01:00+08:00")
    assert len(report["cameras"]) == 7
    first = report["cameras"][0]
    assert len(first["gaps"]) == 1 and first["gaps"][0][1].endswith("44.000+08:00")
    assert first["motion_count"] == 1 and first["motion"][0]["to"] == report["to"]
    assert report["cameras"][1]["gaps"] == [[report["from"], report["to"]]]
    assert index.read_bytes() == before
    with pytest.raises(ValueError):
        coverage(index, "2026-01-01T00:00:00+08:00", "2026-01-03T00:00:00+08:00")


@pytest.mark.parametrize("field", ["event_id", "evidence_ref"])
def test_console_digest_opens_matching_journal_evidence(tmp_path, site, event, field):
    import hashlib

    path = tmp_path / "journal.sqlite"
    with journal(path) as db, db:
        append(db, event)
        append(db, dict(event, event_id="other", track_id="other-track", evidence_ref="different"))
    digest = hashlib.sha256(event[field].encode("ascii")).hexdigest()
    target = tmp_path / "report.html"
    assert render_report(site, target, database=path, evidence=digest)["observations"] == 1
    assert event["event_id"] in target.read_text()
    with pytest.raises(ValueError):
        render_report(site, tmp_path / "unknown.html", database=path, evidence="c" * 64)


def test_coverage_view_emits_only_counts_and_gap_times(tmp_path, site):
    source = tmp_path / "index.json"
    a, b = "2026-01-01T09:00:00+08:00", "2026-01-01T09:10:00+08:00"
    window = {
        "from": a,
        "to": b,
        "cameras": [
            {
                "camera": camera,
                "motion": [{"area": "private-area"}],
                "motion_count": 1,
                "coverage_segments": 0,
                "gaps": [[a, b]],
            }
            for camera in range(1, 8)
        ],
    }
    source.write_text(json.dumps(window))
    target = tmp_path / "coverage.html"
    render_report(site, target, coverage=source)
    assert "private-area" not in target.read_text()
    assert "活动记录与缺口" in target.read_text()
    window["cameras"].pop()
    source.write_text(json.dumps(window))
    with pytest.raises(ValueError):
        render_report(site, tmp_path / "incomplete.html", coverage=source)
