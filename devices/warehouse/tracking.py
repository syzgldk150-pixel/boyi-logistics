"""Conservative tracking of visual candidates. No identity inference from scanner timing."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from math import hypot, isfinite

from .calibration import Camera, Position, number
from .events import reference, stamp

Box = tuple[float, float, float, float]


def _mid(box: Box) -> tuple[float, float]:
    x, y, u, v = box
    return (x + u) * 0.5, (y + v) * 0.5


def _area(b: Box) -> float:
    return (b[2] - b[0]) * (b[3] - b[1])


def _iou(a: Box, b: Box) -> float:
    area = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return area / (_area(a) + _area(b) - area)


def _difference(a, b) -> float:
    return hypot(a[0] - b[0], a[1] - b[1])


def similarity(a: tuple | list, b: tuple | list) -> float:
    if not a or len(a) != len(b):
        return 0.0
    return sum(min(u, v) for u, v in zip(a, b))


def elapsed(now: str, past: str) -> float:
    return (datetime.fromisoformat(now) - datetime.fromisoformat(past)).total_seconds()


@dataclass(frozen=True)
class Detection:
    box: Box
    category: str
    score: float | None = None
    appearance: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        if len(self.box) != 4 or self.category not in {"cargo", "forklift", "pallet_truck", "motion"}:
            raise ValueError("检测框或目标类别无效")
        x, y, u, v = (number(x) for x in self.box)
        if not x < u or not y < v:
            raise ValueError("检测框没有面积")
        if self.score is not None:
            number(self.score)
        if self.appearance and (
            not all(isfinite(i) and i >= 0 for i in self.appearance) or abs(sum(self.appearance) - 1) > 0.001
        ):
            raise ValueError("外观直方图未归一化")


@dataclass
class Observation:
    event: dict
    local: dict


@dataclass
class Track:
    id: str
    category: str
    first: str
    last: str
    current: Box
    anchor: tuple[float, float]
    appearance: tuple[float, ...]
    score: float | None
    stable_since: str
    last_emit: str = ""
    traveled: bool = False
    dropped: bool = False
    relocating: bool = False
    missing: int = 0
    count: int = 1
    previous_evidence: str = ""


def _cost(track: Track, obs: Detection) -> float | None:
    if track.category != obs.category:
        return None
    ratio = min(_area(track.current), _area(obs.box)) / max(_area(track.current), _area(obs.box))
    if ratio < 0.28:
        return None
    distance = _difference(_mid(track.current), _mid(obs.box))
    overlap = _iou(track.current, obs.box)
    gate = min(0.20, 0.035 + 0.78 * _area(track.current) ** 0.5)
    if distance > gate or (distance > 0.08 and overlap < 0.02):
        return None
    affinity = similarity(track.appearance, obs.appearance)
    if track.appearance and obs.appearance and affinity < 0.25:
        return None
    return 0.42 * (1 - overlap) + 0.30 * distance / gate + 0.12 * (1 - ratio) + 0.16 * (1 - affinity)


def _best(candidates: list[tuple[float, int]]) -> int | None:
    ordered = sorted(candidates)
    if not ordered or ordered[0][0] > 0.78 or (len(ordered) > 1 and ordered[1][0] - ordered[0][0] < 0.075):
        return None
    return ordered[0][1]


def match(tracks: list[Track], detections: list[Detection]) -> dict[int, int]:
    """Only mutual, unambiguous matches survive. Ties are not broken by input order."""
    by_track = [[] for _ in tracks]
    by_box = [[] for _ in detections]
    for i, track in enumerate(tracks):
        for j, detection in enumerate(detections):
            cost = _cost(track, detection)
            if cost is not None:
                by_track[i].append((cost, j))
                by_box[j].append((cost, i))
    result = {}
    for i, candidates in enumerate(by_track):
        j = _best(candidates)
        if j is not None and _best(by_box[j]) == i:
            result[i] = j
    return result


class Tracker:
    """Each camera owns a separate track identity. Cross-camera hints are non-authoritative."""

    def __init__(
        self, camera: Camera, source_id: str, *, max_gap: float = 6.0, dwell: float = 4.0, state: dict | None = None
    ):
        self.camera = camera
        self.source_id = source_id
        self.max_gap, self.dwell = number(max_gap, 0.1, 120), number(dwell, 0.5, 600)
        state = state or {}
        self.last = state.get("last", "")
        self.lost = state.get("lost", False)
        self.tracks = [Track(**t) for t in state.get("tracks", [])]

    def snapshot(self) -> dict:
        return {"last": self.last, "lost": self.lost, "tracks": [asdict(t) for t in self.tracks]}

    def _position(self, box: Box) -> Position:
        return self.camera.locate(((box[0] + box[2]) * 0.5, box[3]))

    def _observation(self, t: Track, kind: str) -> Observation:
        p = self._position(t.current)
        t.last_emit = t.last
        return Observation(
            {
                "event_id": reference("event", t.id, t.last, kind),
                "track_id": t.id,
                "camera": self.camera.camera,
                "observed_at": t.last,
                "kind": kind,
                "zone_candidates": list(p.candidates),
                "association": "candidate",
                "code": None,
                "pallet_id": None,
                "evidence_ref": t.previous_evidence,
            },
            {
                "box": list(t.current),
                "category": t.category,
                "score": t.score,
                "regions": list(p.labels),
                "boundary": p.boundary,
                "appearance": list(t.appearance),
                "first_seen": t.first,
            },
        )

    def _lost_target(self, track: Track, at: str, frame_id: str) -> list[Observation]:
        if not track.traveled:
            return []
        last = self._observation(track, "last_seen")
        if track.category != "cargo":
            return [last]
        # The camera is working. End this object's evidence chain without reporting a camera-wide gap,
        # and without using the last clear frame as the current position of an obscured target.
        lost = Observation(
            {
                "event_id": reference("lost", track.id, at),
                "track_id": track.id,
                "camera": self.camera.camera,
                "observed_at": at,
                "kind": "last_seen",
                "zone_candidates": [],
                "association": "unknown",
                "code": None,
                "pallet_id": None,
                "evidence_ref": frame_id,
            },
            {"last_visible": track.last, "last_event": last.event["event_id"]},
        )
        return [last, lost]

    def finish(self) -> list[Observation]:
        results = [self._observation(t, "last_seen") for t in self.tracks if t.traveled and not t.dropped]
        self.tracks.clear()
        return results

    def gap(self, at: str, reason: str) -> list[Observation]:
        at = stamp(at)
        if self.last and at < self.last:
            raise ValueError("机位时间倒退，拒绝沿用旧轨迹")
        if self.lost:
            self.last = at
            return []
        results = self.finish()
        event_id = reference("gap", self.source_id, self.camera.camera, self.last, at)
        results.append(
            Observation(
                {
                    "event_id": event_id,
                    "track_id": event_id,
                    "camera": self.camera.camera,
                    "observed_at": at,
                    "kind": "gap",
                    "zone_candidates": [],
                    "association": "unknown",
                    "code": None,
                    "pallet_id": None,
                },
                {"previous_sample": self.last or None, "reason": reason},
            )
        )
        self.last, self.lost = at, True
        return results

    def step(
        self, at: str, detections: list[Detection], frame_id: str, *, initial_visible: bool = False
    ) -> list[Observation]:
        at = stamp(at)
        if len(detections) > 256:
            raise ValueError("单帧候选过多，未建立轨迹")
        results = []
        if self.last:
            if at <= self.last:
                raise ValueError("同一机位的画面时间必须递增")
            if elapsed(at, self.last) > self.max_gap and not self.lost:
                results += self.gap(at, "sample_gap")
        self.last, self.lost = at, False
        retained = []
        for track in self.tracks:
            if elapsed(at, track.last) > self.max_gap:
                results.extend(self._lost_target(track, at, frame_id))
            else:
                retained.append(track)
        self.tracks = retained
        pairs = match(self.tracks, detections)
        linked = set(pairs.values())
        next_tracks: list[Track] = []
        for i, track in enumerate(self.tracks):
            if i not in pairs:
                track.missing += 1
                if track.missing <= 1 and elapsed(at, track.last) < self.max_gap:
                    next_tracks.append(track)
                else:
                    results.extend(self._lost_target(track, at, frame_id))
                continue
            obs = detections[pairs[i]]
            before = self._position(track.current)
            current = self._position(obs.box)
            track.current, track.last, track.score = obs.box, at, obs.score
            track.appearance, track.previous_evidence = obs.appearance, frame_id
            if track.missing:
                track.stable_since = at
            track.missing = 0
            track.count += 1
            next_tracks.append(track)
            distance = _difference(_mid(obs.box), track.anchor)
            threshold = max(0.014, 0.095 * _area(obs.box) ** 0.5)
            if distance > threshold:
                track.anchor, track.stable_since = _mid(obs.box), at
                departing = track.dropped
                if departing:
                    # A renewed movement invalidates the old placement immediately. A second
                    # placement needs a complete dwell at the new location before "relocate".
                    track.relocating = True
                    kind = "move"
                elif not track.traveled and "unload" in before.roles and track.category != "motion":
                    kind = "pickup"
                else:
                    kind = "move"
                track.dropped = False
                track.traveled = True
                if (
                    departing
                    or not track.last_emit
                    or kind != "move"
                    or current.candidates != before.candidates
                    or elapsed(at, track.last_emit) >= 3.0
                ):
                    results.append(self._observation(track, kind))
            elif (
                track.category == "cargo"
                and track.traveled
                and not track.dropped
                and track.count >= 4
                and "storage" in current.roles
                and "blind" not in current.roles
                and elapsed(at, track.stable_since) >= self.dwell
            ):
                # A stationary forklift never, by itself, means the pallet was dropped.
                track.dropped = True
                results.append(self._observation(track, "relocate" if track.relocating else "drop"))
                track.relocating = False
        for j, obs in enumerate(detections):
            if j in linked:
                continue
            track_id = reference("track", self.source_id, self.camera.camera, at, obs.category, obs.box, j)
            next_tracks.append(
                Track(
                    track_id,
                    obs.category,
                    at,
                    at,
                    obs.box,
                    _mid(obs.box),
                    obs.appearance,
                    obs.score,
                    at,
                    previous_evidence=frame_id,
                )
            )
            if initial_visible:
                results.append(self._observation(next_tracks[-1], "last_seen"))
        self.tracks = next_tracks
        return results


def transition_candidates(
    event: Observation, camera: Camera, prior: list[Observation], *, max_seconds: float = 35.0
) -> list[str]:
    """Surface appearance-matched hypotheses without ever joining waybills or creating confirmed identity."""
    if event.event["kind"] not in {"pickup", "move", "relocate"} or event.local.get("category") == "motion":
        return []
    candidates: dict[str, tuple[float, str]] = {}
    for other in prior:
        if (
            other.event["camera"] not in camera.neighbors
            or other.local.get("category") != event.local.get("category")
            or other.event["kind"] not in {"pickup", "move", "relocate", "last_seen"}
        ):
            continue
        seconds = elapsed(event.event["observed_at"], other.event["observed_at"])
        if not 0 < seconds <= max_seconds:
            continue
        score = similarity(other.local.get("appearance", ()), event.local.get("appearance", ()))
        if score >= 0.70:
            key = other.event["track_id"]
            candidates[key] = max(candidates.get(key, (0.0, "")), (score, other.event["event_id"]))
    # A crowded view is ambiguous. Do not pick an arbitrary subset of equally plausible hypotheses.
    if len(candidates) > 5:
        return []
    return [event_id for _, event_id in sorted(candidates.values(), reverse=True)]
