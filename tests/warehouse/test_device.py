"""Image tests use synthetic signs, QR labels, boxes and MJPEG only."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta

import pytest

from devices.warehouse.__main__ import main
from devices.warehouse.events import journal, query_events, read_only, stamp
from devices.warehouse.report import render_report
from devices.warehouse.survey import survey
from devices.warehouse.tracking import Detection
from devices.warehouse.vision import LabelReader, TemplateDetector, preview
from devices.warehouse.worker import Worker, analyze_video, capture, mark, recorder

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

START = "2026-01-01T08:00:00+08:00"


def moment(i):
    return stamp(datetime.fromisoformat(START) + timedelta(seconds=i))


def footage(tmp_path, frames, fps=10, name="clip.avi"):
    height, width = frames[0].shape[:2]
    path = tmp_path / name
    stream = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
    if not stream.isOpened():
        pytest.fail("Installed OpenCV must support MJPEG")
    try:
        for frame in frames:
            stream.write(frame)
    finally:
        stream.release()
    return path


def moving_box():
    texture = np.random.default_rng(120).integers(38, 255, (48, 64, 3), dtype=np.uint8)
    output = []
    for x in list(range(24, 96, 4)) + [96] * 50 + list(range(96, 172, 4)) + [168] * 50:
        frame = np.full((180, 320, 3), 16, np.uint8)
        frame[45:93, x : x + 64] = texture
        output.append(frame)
    return output


def test_motion_video_full_and_checkpoint_resume_match(site, tmp_path):
    path = footage(tmp_path, moving_box())
    full, paused = tmp_path / "full.sqlite", tmp_path / "paused.sqlite"
    first = analyze_video(full, site, 1, path, START, interval=0.2, keep=2)
    assert first["complete"] and first["new_events"] > 0
    partial = analyze_video(paused, site, 1, path, START, interval=0.2, max_samples=7, keep=2)
    assert partial["processed"] == 7 and not partial["complete"]
    second = analyze_video(paused, site, 1, path, START, interval=0.2, keep=2)
    assert second["complete"] and partial["processed"] + second["processed"] == first["processed"]
    assert not analyze_video(paused, site, 1, path, START, interval=0.2)["processed"]
    assert query_events(full) == query_events(paused)
    with read_only(full) as db:
        assert 1 <= db.execute("SELECT count(*) FROM samples").fetchone()[0] <= 2
    assert all(e["kind"] in {"move", "last_seen"} and e["code"] is None for e in query_events(full)["events"])


def test_same_camera_reacquisition_motion_drop_and_relocate(tmp_path, site):
    images = moving_box()
    path = footage(tmp_path, images)
    bounds = (24 / 320, 45 / 180, 88 / 320, 93 / 180)
    detector = TemplateDetector(images[0], bounds)
    assert len(detector.detect(images[0])) == 1
    assert detector.scores["fixed"] > 0.999
    double = images[0].copy()
    double[45:93, 196:260] = double[45:93, 24:88]
    assert detector.detect(double) == []
    with pytest.raises(ValueError):
        detector.detect(images[0][1:])
    with pytest.raises(ValueError):
        TemplateDetector(np.zeros_like(images[0]), bounds)
    db = tmp_path / "matcher.sqlite"
    result = analyze_video(db, site, 1, path, START, detector=detector, detector_id="synthetic-reference", interval=0.2)
    assert result["complete"]
    events = query_events(db)["events"]
    kinds = [e["kind"] for e in events]
    assert {"pickup", "drop", "relocate", "last_seen"} <= set(kinds)
    assert len({e["track_id"] for e in events}) == 1
    assert all(e["code"] is None and e["association"] == "candidate" for e in events)
    with read_only(db) as conn:
        detail = [json.loads(row[0]) for row in conn.execute("SELECT local FROM events")]
    assert any(item.get("match", {}).get("best", 0) > 0.9 for item in detail)


def test_real_qr_decoder_and_unique_cargo_enclosure(site, tmp_path):
    if not hasattr(cv2, "QRCodeEncoder_create") or not hasattr(cv2, "barcode_BarcodeDetector"):
        pytest.skip("Device decoder needs OpenCV QR and barcode support")
    code = "DEMOQR001"
    qr = cv2.QRCodeEncoder_create().encode(code)
    image = np.full((400, 600, 3), 255, np.uint8)
    image[80:240, 160:320] = cv2.cvtColor(
        cv2.resize(qr, (160, 160), interpolation=cv2.INTER_NEAREST), cv2.COLOR_GRAY2BGR
    )
    reader = LabelReader({code})
    assert set(reader.read(image)) == {code}
    assert not LabelReader({"OTHER001"}).read(image)

    class FakeCargo:
        label = "test"
        items = []

        def detect(self, frame):
            return self.items

    detector = FakeCargo()
    path = tmp_path / "barcode.sqlite"
    cargo = Detection((0.2, 0.1, 0.60, 0.72), "cargo", 0.7)
    with journal(path) as db:
        worker = Worker(db, site, 1, "synthetic-label", detector=detector, labels=reader)
        worker.observe(image, moment(0), 0)
        assert not query_events(path, code=code)["events"]
        detector.items = [cargo, Detection((0.22, 0.12, 0.62, 0.74), "cargo", 0.9)]
        worker.observe(image, moment(1), 1)
        assert not query_events(path, code=code)["events"]
        detector.items = [cargo]
        worker.observe(image, moment(2), 2)
        worker.observe(image, moment(3), 3)
        piece = query_events(path, code=code)["events"]
        assert len(piece) == 1 and piece[0]["observed_at"] == moment(2)
        assert piece[0]["track_id"] in {t.id for t in worker.tracker.tracks}
        assert piece[0]["zone_candidates"] == ["演示甲"]
        assert piece[0]["association"] == "piece" and piece[0]["pallet_id"] is None
        worker.gap(moment(4))
        detector.items = []
        worker.observe(image, moment(5), 4)
        assert len(query_events(path, code=code)["events"]) == 1


def test_read_errors_create_one_camera_specific_gap_without_logging_exception(site, tmp_path, monkeypatch):
    calls, summary = [], []
    image = preview(moving_box()[0])

    def read(camera):
        calls.append(camera)
        if camera == 1:
            raise ConnectionError("private mock failure")
        if camera == 3:
            return b"broken"
        return image

    path = tmp_path / "live.sqlite"
    result = capture(path, site, read, interval=0.5, max_cycles=2, notify=summary.append)
    assert result["failed"] == 4 and result["processed"] == 2
    assert calls == [1, 2, 3, 1, 2, 3]
    assert "private mock failure" not in str(summary)
    gaps = query_events(path)["events"]
    assert len(gaps) == 2 and {e["camera"] for e in gaps} == {1, 3}
    assert all(e["kind"] == "gap" and e["code"] is None for e in gaps)


def test_manual_observation_keeps_both_times_and_opaque_reference(site, tmp_path):
    image = tmp_path / "test-box.jpg"
    image.write_bytes(preview(moving_box()[0]))
    path = tmp_path / "manual.sqlite"
    box = (0.31, 0.12, 0.58, 0.5)
    source = mark(path, site, 1, image, moment(400), box, osd=moment(263), kind="drop")
    assert mark(path, site, 1, image, moment(400), box, osd=moment(263), kind="drop") == source
    wire = query_events(path)["events"]
    assert len(wire) == 1 and wire[0]["event_id"] == source
    assert wire[0]["zone_candidates"] == ["演示甲"] and wire[0]["observed_at"] == moment(400)
    assert "osd" not in wire[0] and str(image) not in str(wire)
    out = tmp_path / "manual.html"
    render_report(site, out, database=path, evidence=wire[0]["evidence_ref"])
    report = out.read_text()
    assert moment(263) in report and moment(400) in report and "data:image/jpeg;base64" in report


def test_anonymous_sign_grounding_and_exclusive_report(site, tmp_path):
    image = np.full((320, 240, 3), 175, np.uint8)
    image[80:120, 100:160] = (165, 69, 17)
    video = footage(tmp_path, [image] * 10)
    points = [
        {
            "name": "演示甲",
            "time_s": 0.2,
            "center": [0.51, 0.31],
            "group": "虚构长墙",
            "cameras": [1],
            "note": "示例区域，按现场核对。",
        }
    ]
    annotations, folder = tmp_path / "points.json", tmp_path / "study"
    annotations.write_text(json.dumps(points))
    assert survey(video, annotations, folder, site) == {"landmarks": 1}
    data = json.loads((folder / "study.json").read_text())
    assert len(data["landmarks"][0]["boxes"]) == 1
    assert abs(data["landmarks"][0]["pts_seconds"] - 0.2) < 0.0001
    render_report(site, tmp_path / "out.html", study=folder / "study.json")
    assert "演示甲" in (tmp_path / "out.html").read_text()
    points[0]["center"] = [0.89, 0.8]
    annotations.write_text(json.dumps(points))
    with pytest.raises(ValueError):
        survey(video, annotations, tmp_path / "invalid", site)


def test_local_recorder_adapter_restores_import_state(tmp_path):
    package = tmp_path / "warehouse_vision"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "config.py").write_text("def load_nvr_config(): return None\n")
    (package / "hik_readonly.py").write_text(
        "class ReadOnlyHikClient:\n"
        "    def __init__(self, config, *, timeout): assert timeout==4\n"
        "    def snapshot(self, camera): return b'mock-image'\n"
    )
    original = list(sys.path)
    with recorder(tmp_path) as read:
        assert read(2) == b"mock-image"
        assert "_boyi_local_recorder.config" in sys.modules
    assert not any(name.startswith("_boyi_local_recorder") for name in sys.modules)
    assert sys.path == original


def test_cli_analyze_then_report_and_validate(tmp_path, capsys):
    site = tmp_path / "site.json"
    assert main(["init-site", "--output", str(site)]) == 0
    assert main(["validate", "--site", str(site)]) == 0
    video = footage(tmp_path, moving_box())
    database, target = tmp_path / "events.sqlite", tmp_path / "report.html"
    base = ["--site", str(site), "--database", str(database)]
    assert main(["analyze", *base, "--camera", "1", "--video", str(video), "--interval", ".2", "--start", START]) == 0
    assert main(["report", *base, "--output", str(target)]) == 0
    assert target.stat().st_size > 15000
    assert not capsys.readouterr().err


def test_first_static_capture_is_previewable_without_making_up_motion(site, tmp_path):
    path = tmp_path / "static.sqlite"
    with journal(path) as db:
        worker = Worker(db, site, 1, "static")
        worker.observe(moving_box()[0], START, 0)
    assert query_events(path)["events"] == []
    assert render_report(site, tmp_path / "static.html", database=path) == {
        "landmarks": 0,
        "views": 1,
        "observations": 0,
    }


def test_dual_clocks_preserved_for_each_recording_without_default_offset(site, tmp_path):
    path = footage(tmp_path, moving_box())
    for clock, label in [(moment(12), "known"), (None, "unknown")]:
        db = tmp_path / (label + ".sqlite")
        analyze_video(db, site, 1, path, moment(100), interval=0.2, osd_start=clock)
        with read_only(db) as conn:
            rows = conn.execute("SELECT at,local FROM events").fetchall()
        assert rows
        for at, local in rows:
            details = json.loads(local)
            if clock:
                delta = datetime.fromisoformat(at) - datetime.fromisoformat(details["osd"])
                assert delta.total_seconds() == 88
            else:
                assert "osd" not in details


def test_gap_on_scene_change_prevents_reusing_old_object_identity(site, tmp_path):
    image = np.random.default_rng(4).integers(0, 256, (18, 32), dtype=np.uint8)
    image = cv2.cvtColor(cv2.resize(image, (320, 180), interpolation=cv2.INTER_NEAREST), cv2.COLOR_GRAY2BGR)
    path = tmp_path / "illumination.sqlite"
    with journal(path) as db:
        worker = Worker(db, site, 1, "scene")
        worker.observe(image, moment(0), 0)
        worker.observe(255 - image, moment(1), 1)
        worker.observe(255 - image, moment(2), 2)
        assert worker.cursor == 2
    assert [e["kind"] for e in query_events(path)["events"]] == ["gap"]


def test_reference_compare_cli_saves_only_scores_and_normalized_box(tmp_path):
    image = moving_box()[0]
    reference, before = tmp_path / "reference.jpg", tmp_path / "before.jpg"
    reference.write_bytes(preview(image))
    before.write_bytes(preview(np.full_like(image, 15)))
    target = tmp_path / "compare.json"
    assert (
        main(
            [
                "compare",
                "--reference",
                str(reference),
                "--box",
                ".075",
                ".25",
                ".275",
                ".51666667",
                "--images",
                str(before),
                str(reference),
                "--output",
                str(target),
            ]
        )
        == 0
    )
    output = target.read_text()
    assert "reference.jpg" not in output
    results = json.loads(output)["comparisons"]
    assert len(results) == 2 and results[0]["candidate_box"] is None
    assert results[1]["candidate_box"] and results[1]["fixed"] > 0.999


def test_resume_recovers_last_visible_evidence_before_a_gap(site, tmp_path):
    path = tmp_path / "paused.sqlite"

    class Detector:
        label = "fake"
        items = []

        def detect(self, image):
            return self.items

    detector = Detector()
    with journal(path) as db:
        worker = Worker(db, site, 1, "synthetic", detector=detector)
        for i, a in enumerate((0.15, 0.20, 0.25)):
            detector.items = [Detection((a, 0.3, a + 0.12, 0.52), "cargo")]
            expected = np.full((120, 180, 3), 20 + i * 70, dtype=np.uint8)
            worker.observe(expected, moment(i), i)
    with journal(path) as db:
        worker = Worker(db, site, 1, "synthetic", detector=detector)
        worker.gap(moment(8))
        saved = db.execute("""
            SELECT jpeg FROM samples WHERE ref=(SELECT json_extract(wire,'$.evidence_ref')
            FROM events WHERE json_extract(wire,'$.kind')='last_seen')
        """).fetchone()
    assert saved and saved[0] == preview(expected)
