from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from devices.warehouse.calibration import Region, Site
from devices.warehouse.events import stamp, validate
from devices.warehouse.tracking import Detection, Observation, Tracker, transition_candidates


def moment(seconds):
    return stamp(datetime.fromisoformat("2026-01-01T00:00:00+08:00") + timedelta(seconds=seconds))


def item(x, *, y=0.5, category="cargo", appearance=(0.75, 0.25)):
    return Detection((x - 0.08, y - 0.16, x + 0.08, y), category, 0.8, appearance)


def at(tracker, seconds, *items):
    result = tracker.step(moment(seconds), list(items), "frame:" + str(seconds))
    for obs in result:
        validate(obs.event)
    return result


def test_fuzzy_adjacent_zones_unknown_boundary_and_blind_override(site):
    camera = site.cameras[1]
    assert camera.locate((0.42, 0.5)).candidates == ("演示甲",)
    for x in (0.52, 0.54, 0.55, 0.57, 0.58):
        position = camera.locate((x, 0.5))
        assert position.candidates == ("演示甲", "演示乙")
        assert position.boundary
    for x in (0.23, 0.25, 0.26, 0.83, 0.86):
        assert not camera.locate((x, 0.5)).candidates
    assert not camera.locate((0.72, 0.5)).candidates
    assert "blind" in camera.locate((0.72, 0.5)).roles
    assert camera.locate((0.72, 0.72)).candidates == ("演示乙",)
    assert not site.cameras[3].locate((0.2, 0.5)).roles


@pytest.mark.parametrize(
    "polygon",
    [
        [[0, 0], [1, 0], [1, 0]],
        [[0, 0], [1, 1], [0, 1], [0.9, 0]],
        [[0, 0], [0.2, 0.2], [0.3, 0.3]],
        [[0, 0], [1.1, 0.2], [0, 0.9]],
        [[0, 0], [float("nan"), 0.2], [0, 0.9]],
        [[0, 0], [True, 0.2], [0, 0.9]],
    ],
)
def test_reject_malformed_regions(polygon):
    with pytest.raises(ValueError):
        Region.parse({"role": "storage", "label": "演示", "margin": 0.025, "polygon": polygon})


def test_calibration_does_not_map_a_lane_to_a_station(site):
    doc = deepcopy(site.document)
    doc["cameras"][0]["regions"][0]["station"] = "禁止"
    with pytest.raises(ValueError):
        Site.parse(doc)
    doc = deepcopy(site.document)
    doc["cameras"][0]["neighbors"] = [7]
    with pytest.raises(ValueError):
        Site.parse(doc)


def test_moving_cargo_drop_then_secondary_movement_and_resume(site):
    t = Tracker(site.cameras[1], "demo")
    result = []
    for i, x in enumerate([0.18, 0.23, 0.30, 0.36, 0.4, 0.4, 0.4]):
        result += at(t, i, item(x))
    t = Tracker(site.cameras[1], "demo", state=t.snapshot())
    for i, x in enumerate([0.4, 0.4, 0.4, 0.46, 0.52, 0.58], start=7):
        result += at(t, i, item(x))
    assert len({o.event["track_id"] for o in result}) == 1
    drops = [o for o in result if o.event["kind"] == "drop"]
    assert len(drops) == 1
    assert drops[0].event["zone_candidates"] == ["演示甲"]
    assert drops[0].event["observed_at"] == moment(8)
    assert result[0].event["kind"] == "pickup"
    assert [e.event["kind"] for e in result if e.event["observed_at"] == moment(10)] == ["move"]
    assert "relocate" not in [o.event["kind"] for o in result]
    t = Tracker(site.cameras[1], "demo", state=t.snapshot())
    for i in range(13, 18):
        result += at(t, i, item(0.62))
    assert result[-1].event["kind"] == "relocate"
    assert result[-1].event["zone_candidates"] == ["演示乙"]
    assert result[-1].event["observed_at"] == moment(17)
    assert all(o.event["code"] is None and o.event["association"] == "candidate" for o in result)
    assert not {"split", "load"} & {o.event["kind"] for o in result}
    assert not t.finish()


@pytest.mark.parametrize("category", ["motion", "forklift", "pallet_truck"])
def test_idle_vehicle_or_motion_is_not_a_delivery(site, category):
    t = Tracker(site.cameras[1], "vehicle")
    all_events = []
    for i, x in enumerate([0.18, 0.23, 0.3, 0.36, 0.4] + [0.4] * 8):
        all_events.extend(at(t, i, item(x, category=category)))
    assert all(e.event["kind"] not in {"drop", "load", "split"} for e in all_events)
    if category == "motion":
        assert all(e.event["kind"] != "pickup" for e in all_events)


def test_unmoved_stacks_and_blind_spot_do_not_emit_a_drop(site):
    t = Tracker(site.cameras[1], "stacks")
    result = []
    for i in range(12):
        result += at(t, i, item(0.42), item(min(0.74, 0.62 + 0.04 * i)))
    assert all(o.event["kind"] != "drop" for o in result)
    assert all(o.local["box"][0] > 0.5 for o in result)


def test_gap_ends_identity_and_shows_last_visible_frame(site):
    t = Tracker(site.cameras[1], "gap")
    at(t, 0, item(0.28))
    first = at(t, 1, item(0.34))[0]
    assert not at(t, 3)
    last_seen, gap = at(t, 12, item(0.35))
    assert last_seen.event["observed_at"] == moment(1)
    assert first.event["track_id"] == last_seen.event["track_id"] != t.tracks[0].id
    assert gap.event["kind"] == "gap"
    assert gap.event["event_id"] == gap.event["track_id"]
    assert gap.event["association"] == "unknown"
    assert not gap.event["zone_candidates"]
    assert "evidence_ref" not in gap.event
    t.gap(moment(18), "read_error")
    assert not t.gap(moment(19), "read_error")
    with pytest.raises(ValueError):
        at(t, 10, item(0.21))


def test_missing_detection_does_not_bridge_long_elapsed_track(site):
    t = Tracker(site.cameras[1], "delayed")
    at(t, 0, item(0.3))
    old = t.tracks[0].id
    at(t, 4)
    at(t, 8, item(0.3))
    assert t.tracks[0].id != old


def test_ambiguous_crossing_and_appearance_changes_do_not_pick_an_identity(site):
    t = Tracker(site.cameras[1], "conflict")
    at(t, 0, item(0.38), item(0.42))
    old = {x.id for x in t.tracks}
    at(t, 1, item(0.40))
    active = [x for x in t.tracks if x.last == moment(1)]
    assert len(active) == 1 and active[0].id not in old
    t = Tracker(site.cameras[1], "different")
    at(t, 0, item(0.3, appearance=(1.0, 0.0)))
    old = t.tracks[0].id
    at(t, 1, item(0.31, appearance=(0.0, 1.0)))
    assert all(x.id != old for x in t.tracks if x.last == moment(1))


def test_neighbor_matches_are_only_hints_and_never_assign_identity(site, event):
    first = Observation(
        dict(event, kind="move", observed_at=moment(20)), {"category": "cargo", "appearance": [0.8, 0.2]}
    )
    prior = Observation(
        dict(event, kind="last_seen", camera=2, observed_at=moment(0)),
        {"category": "cargo", "appearance": [0.81, 0.19]},
    )
    second = deepcopy(prior)
    second.event["camera"] = 3
    second.event["event_id"] = "other"
    assert transition_candidates(first, site.cameras[1], [prior, second]) == [prior.event["event_id"]]
    assert first.event["code"] is None and first.event["association"] == "candidate"
    crowd = [Observation(dict(prior.event, event_id=f"hint:{i}", track_id=f"track:{i}"), prior.local) for i in range(6)]
    assert not transition_candidates(first, site.cameras[1], crowd)
    first.event["observed_at"] = moment(36)
    assert not transition_candidates(first, site.cameras[1], [prior])


def test_an_aisle_overlapping_named_storage_is_not_unique_evidence(site):
    doc = deepcopy(site.document)
    lane = deepcopy(doc["cameras"][0]["regions"][1])
    lane.update(label="临时通道", role="aisle", station=None)
    doc["cameras"][0]["regions"].append(lane)
    current = Site.parse(doc).cameras[1].locate((0.4, 0.5))
    assert current.boundary and not current.candidates


def test_occluded_drop_invalidates_only_one_track_without_asserting_its_old_position(site):
    tracker = Tracker(site.cameras[1], "occlusion")
    for i, x in enumerate([0.22, 0.29, 0.36, 0.4, 0.4, 0.4, 0.4, 0.4]):
        results = at(tracker, i, item(x), item(0.61))
    drop = results[0].event
    assert drop["kind"] == "drop"
    assert not at(tracker, 8, item(0.61))
    last, lost = at(tracker, 9, item(0.61))
    assert last.event["observed_at"] == moment(7) and last.event["evidence_ref"] == "frame:7"
    assert lost.event["track_id"] == drop["track_id"] and lost.event["evidence_ref"] == "frame:9"
    assert lost.event["association"] == "unknown" and lost.event["kind"] == "last_seen"
    assert lost.event["observed_at"] == moment(9) and lost.local["last_visible"] == moment(7)
    assert lost.event["code"] is None and lost.event["zone_candidates"] == []
    assert len(tracker.tracks) == 1 and tracker.tracks[0].id != drop["track_id"]
    assert not at(tracker, 10, item(0.4), item(0.61))
    assert drop["track_id"] not in {track.id for track in tracker.tracks}


def test_no_second_drop_if_the_camera_loses_a_pallet_still_moving(site):
    tracker = Tracker(site.cameras[1], "still-moving")
    for i, x in enumerate([0.20, 0.26, 0.32, 0.4, 0.4, 0.4, 0.4, 0.4]):
        evidence = at(tracker, i, item(x))
    assert evidence[0].event["kind"] == "drop"
    departing = at(tracker, 8, item(0.44))
    assert [e.event["kind"] for e in departing] == ["move"]
    interrupted = tracker.gap(moment(9), "capture_unavailable")
    assert all(e.event["kind"] not in {"drop", "relocate"} for e in interrupted)
