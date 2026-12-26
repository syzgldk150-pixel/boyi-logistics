"""Local camera/video workers and atomic source checkpoints. No network listener."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .calibration import Site, number
from .events import KINDS, LOCAL, append, checkpoint, get_checkpoint, journal, reference, stamp, trim_thumbnails
from .tracking import Detection, Observation, Tracker, elapsed, transition_candidates
from .vision import (
    CargoDetector,
    LabelReader,
    MotionDetector,
    SceneChanged,
    TemplateDetector,
    decode,
    load_jpeg,
    preview,
)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as file:
        for batch in iter(lambda: file.read(1024 * 1024), b""):
            h.update(batch)
    return h.hexdigest()


class Worker:
    """Single-writer, multi-camera worker. A failed commit terminates the process, never skips a frame."""

    def __init__(
        self,
        db: sqlite3.Connection,
        site: Site,
        camera: int,
        source: str,
        *,
        detector: CargoDetector | TemplateDetector | None = None,
        labels: LabelReader | None = None,
        max_gap: float = 6.0,
        dwell: float = 4.0,
        keep: int = 1024,
        clocks: tuple[datetime, datetime] | None = None,
    ):
        if camera not in site.cameras:
            raise ValueError("该机位尚未标定")
        self.db, self.site, self.camera, self.labels = db, site, site.cameras[camera], labels
        if type(keep) is not int or not 1 <= keep <= 50_000:
            raise ValueError("缩略图缓存数量无效")
        self.keep = keep
        self.key = reference(
            "source",
            source,
            site.revision,
            camera,
            max_gap,
            dwell,
            detector.label if detector else "motion",
            sorted(labels.allowed) if labels else None,
        )
        state = get_checkpoint(db, self.key) or {}
        self.tracker = Tracker(self.camera, self.key, max_gap=max_gap, dwell=dwell, state=state.get("tracker"))
        self.detector = detector or MotionDetector(state.get("grey"))
        self.reads = state.get("reads", {})
        self.cursor = state.get("cursor", -1)
        self.finished = state.get("finished", False)
        self.new_events = 0
        self.clocks = clocks
        self._pending = {key: base64.b64decode(value, validate=True) for key, value in state.get("pending", {}).items()}
        self._view_key = "view:" + str(camera)
        previous_view = get_checkpoint(db, self._view_key) or {}
        self._view_time = previous_view.get("at") if previous_view.get("site_revision") == site.revision else None

    def _prior(self, at: str) -> list[Observation]:
        since = stamp(datetime.fromisoformat(at) - timedelta(seconds=35))
        rows = self.db.execute(
            "SELECT wire,local FROM events WHERE at BETWEEN ? AND ? ORDER BY at DESC,seq DESC LIMIT 500", (since, at)
        )
        result = []
        interrupted = set()
        for wire, local in rows:
            old, details = json.loads(wire), json.loads(local)
            if details.get("site_revision") != self.site.revision:
                continue
            if old["kind"] == "gap":
                interrupted.add(old["camera"])
            if old["camera"] not in interrupted and old["association"] == "candidate":
                result.append(Observation(old, details))
        return result

    def _save(self, observations: list[Observation], *, frame_id: str = "", image=None) -> None:
        jpeg = None
        seen = 0
        stored = False
        with self.db:
            prior = None
            for obs in observations:
                obs.local.update(site_revision=self.site.revision, detector=self.detector.label, source=self.key)
                if self.clocks:
                    start, osd = self.clocks
                    delta = datetime.fromisoformat(obs.event["observed_at"]) - start
                    obs.local["osd"] = stamp(osd + delta)
                if obs.event["kind"] in {"pickup", "move", "relocate"} and obs.local.get("category") not in {
                    None,
                    "motion",
                }:
                    if prior is None:
                        prior = self._prior(obs.event["observed_at"])
                    obs.local["transition_candidates"] = transition_candidates(obs, self.camera, prior)
                use_image = image is not None and obs.event.get("evidence_ref") == frame_id
                if use_image and jpeg is None:
                    jpeg = preview(image)
                evidence = jpeg if use_image else self._pending.get(obs.event.get("evidence_ref"))
                seen += append(self.db, obs.event, local=obs.local, jpeg=evidence)
                stored = stored or evidence is not None
            if stored:
                trim_thumbnails(self.db, self.keep)
            # Hold at most two frames for a target's final sighting. An occluded frame must not
            # replace the last visible image. Keep one calibration preview per camera independently.
            visible = {t.previous_evidence for t in self.tracker.tracks if t.traveled}
            self._pending = {ref: data for ref, data in self._pending.items() if ref in visible}
            save_view = image is not None and (not self._view_time or elapsed(self.tracker.last, self._view_time) >= 60)
            if image is not None and (save_view or frame_id in visible):
                if jpeg is None:
                    jpeg = preview(image)
                if frame_id in visible:
                    self._pending[frame_id] = jpeg
                if save_view:
                    self._view_time = self.tracker.last
                    checkpoint(
                        self.db,
                        self._view_key,
                        {
                            "camera": self.camera.camera,
                            "at": self._view_time,
                            "site_revision": self.site.revision,
                            "jpeg": base64.b64encode(jpeg).decode("ascii"),
                        },
                    )
            checkpoint(
                self.db,
                self.key,
                {
                    "cursor": self.cursor,
                    "finished": self.finished,
                    "tracker": self.tracker.snapshot(),
                    "reads": self.reads,
                    "pending": {key: base64.b64encode(value).decode("ascii") for key, value in self._pending.items()},
                    "grey": self.detector.snapshot() if isinstance(self.detector, MotionDetector) else None,
                },
            )
        self.new_events += seen

    def _read_labels(self, frame, frame_id, at, observations) -> list[Observation]:
        if self.labels is None:
            return []
        results = []
        current = {}
        for code, box in self.labels.read(frame).items():
            # A decoded string can come from a wall pattern or from a neighboring package.
            # Require the entire code to be inside one unique current cargo detection.
            items = [
                t
                for t in self.tracker.tracks
                if t.category == "cargo"
                and t.last == at
                and t.current[0] <= box[0] < box[2] <= t.current[2]
                and t.current[1] <= box[1] < box[3] <= t.current[3]
            ]
            if len(items) != 1:
                continue
            track = items[0]
            a, _, b, v = track.current
            zones = list(self.camera.locate(((a + b) / 2, v)).candidates)
            identity = reference("label", self.key, track.id, code)
            kind = next(
                (
                    o.event["kind"]
                    for o in observations
                    if o.event["track_id"] == track.id and o.event["observed_at"] == at
                ),
                "last_seen",
            )
            previous = self.reads.get(identity)
            if (
                kind == "last_seen"
                and previous
                and previous[1] == zones
                and (track.dropped or elapsed(at, previous[0]) < 10)
            ):
                current[identity] = previous
                continue
            current[identity] = [at, zones]
            results.append(
                Observation(
                    {
                        "event_id": reference("read", frame_id, identity),
                        "camera": self.camera.camera,
                        "track_id": track.id,
                        "observed_at": at,
                        "kind": kind,
                        "zone_candidates": zones,
                        "association": "piece",
                        "code": code,
                        "pallet_id": None,
                        "evidence_ref": frame_id,
                    },
                    {"box": box, "category": "visible_barcode", "enclosure_count": len(items)},
                )
            )
        self.reads = current
        return results

    def observe(self, image, at: str, cursor: int) -> None:
        if self.finished or cursor <= self.cursor:
            raise ValueError("重复或已完成的采样位置")
        at = stamp(at)
        frame_id = reference("frame", self.key, at)
        if self.tracker.last and elapsed(at, self.tracker.last) > self.tracker.max_gap:
            if isinstance(self.detector, MotionDetector):
                self.detector.grey = None
            self.reads = {}
        try:
            detections = self.detector.detect(image)
        except SceneChanged:
            self.reads = {}
            self.cursor = cursor
            self._save(self.tracker.gap(at, "scene_changed"))
            return
        template = isinstance(self.detector, TemplateDetector)
        obs = self.tracker.step(at, detections, frame_id, initial_visible=template)
        if template:
            for item in obs:
                if item.event.get("evidence_ref") == frame_id:
                    item.local["match"] = self.detector.scores
        obs += self._read_labels(image, frame_id, at, obs)
        self.cursor = cursor
        self._save(obs, frame_id=frame_id, image=image)

    def gap(self, at: str) -> None:
        if isinstance(self.detector, MotionDetector):
            self.detector.grey = None
        self.reads = {}
        self._save(self.tracker.gap(at, "capture_unavailable"))

    def finish(self) -> None:
        self.finished = True
        self._save(self.tracker.finish())


def video_frames(path: Path, *, offset: int = 0, interval: float = 0.5) -> Iterator[tuple[int, float, object]]:
    """Use decoded presentation timestamps, not frame_no / guessed FPS (mobile clips may be VFR)."""
    import cv2

    if path.suffix.lower() not in {".mp4", ".avi", ".mov", ".mkv", ".m4v"} or not path.is_file():
        raise ValueError("请选择本地录像文件")
    number(interval, 0.04, 10)
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise ValueError("无法打开指定录像")
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if offset:
            if (
                not capture.set(cv2.CAP_PROP_POS_FRAMES, offset)
                or round(capture.get(cv2.CAP_PROP_POS_FRAMES)) != offset
            ):
                raise ValueError("无法定位录像断点")
        seen, last_seconds, last_sample = offset, None, None
        while True:
            ok, image = capture.read()
            if not ok:
                break
            t = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if not 0 <= t < 10**8 or (last_seconds is not None and t <= last_seconds):
                raise ValueError("视频时间戳无效，不能推算录像时间")
            last_seconds = t
            # Keep a deterministic sampling grid on resume.
            slot = int((t + 1e-6) / interval)
            if last_sample is None or slot > last_sample:
                yield seen, t, image
                last_sample = slot
            seen += 1
        if last_seconds is None or (total > 0 and seen < total):
            raise ValueError("录像解码不完整，已保留最后成功断点")
    finally:
        capture.release()


def analyze_video(
    database: Path,
    site: Site,
    camera: int,
    file: Path,
    start: str,
    *,
    interval: float = 0.5,
    detector=None,
    detector_id: str = "motion:v1",
    labels=None,
    max_samples: int | None = None,
    keep: int = 1024,
    osd_start: str | None = None,
) -> dict:
    start_time = datetime.fromisoformat(stamp(start))
    if not file.is_file() or file.suffix.lower() not in {".mp4", ".avi", ".mov", ".mkv", ".m4v"}:
        raise ValueError("输入必须是本地录像")
    if max_samples is not None and max_samples < 1:
        raise ValueError("本次样本数量必须为正整数")
    number(interval, 0.04, 6.0)
    clocks = (start_time, datetime.fromisoformat(stamp(osd_start))) if osd_start is not None else None
    source = reference(
        "clip",
        digest(file),
        start_time.isoformat(),
        interval,
        detector_id,
        stamp(osd_start) if osd_start is not None else None,
    )
    samples = 0
    with journal(database) as db:
        worker = Worker(db, site, camera, source, detector=detector, labels=labels, keep=keep, clocks=clocks)
        if not worker.finished:
            # Re-read the last decoded frame to recover the correct VFR sampling grid.
            frames = video_frames(file, offset=max(0, worker.cursor), interval=interval)
            try:
                for no, seconds, frame in frames:
                    if no == worker.cursor:
                        if worker.tracker.last != stamp(start_time + timedelta(seconds=seconds)):
                            raise ValueError("断点时刻与录像不一致")
                        continue
                    worker.observe(frame, stamp(start_time + timedelta(seconds=seconds)), no)
                    samples += 1
                    if max_samples and samples >= max_samples:
                        break
                else:
                    worker.finish()
            finally:
                frames.close()
        return {
            "processed": samples,
            "new_events": worker.new_events,
            "last_frame": worker.cursor,
            "complete": worker.finished,
        }


@contextmanager
def recorder(project: Path) -> Iterator[Callable]:
    """Load the trusted local recorder client by verified package path, never via cwd or global sys.path."""
    import importlib
    import importlib.util
    import sys

    package = project.expanduser().resolve(strict=True) / "warehouse_vision"
    package_name = "_boyi_local_recorder"
    if package_name in sys.modules:
        raise RuntimeError("本地录像连接器已加载")
    spec = importlib.util.spec_from_file_location(
        package_name, package / "__init__.py", submodule_search_locations=[str(package)]
    )
    if spec is None or spec.loader is None:
        raise ValueError("无法加载仓库只读客户端")
    module = importlib.util.module_from_spec(spec)
    try:
        sys.modules[package_name] = module
        spec.loader.exec_module(module)
        loader = importlib.import_module(package_name + ".config")
        api = importlib.import_module(package_name + ".hik_readonly")
        config = loader.load_nvr_config()
        # Distinct sessions: the recorder's underlying HTTP client is not shared across camera threads.
        clients = {i: api.ReadOnlyHikClient(config, timeout=4) for i in range(1, 8)}
        yield lambda channel: clients[channel].snapshot(channel)
    finally:
        for key in list(sys.modules):
            if key == package_name or key.startswith(package_name + "."):
                sys.modules.pop(key, None)


def capture(
    database: Path,
    site: Site,
    read: Callable[[int], bytes],
    *,
    interval: float = 2,
    detector=None,
    detector_id: str = "motion:v1",
    labels=None,
    max_cycles: int | None = None,
    keep: int = 1024,
    notify: Callable[[dict], None] | None = None,
) -> dict:
    """Stagger snapshot requests. A failed screen is a gap, not a frame with no activity."""
    number(interval, 0.5, 5.0)
    if max_cycles is not None and max_cycles < 1:
        raise ValueError("采样轮数必须为正整数")
    cycles, failures, samples = 0, 0, 0
    with journal(database) as db:
        source = reference("live", detector_id, interval)
        workers = [
            Worker(db, site, ch, source, detector=detector, labels=labels, keep=keep) for ch in sorted(site.cameras)
        ]

        def fetch(camera: int, scheduled: float):
            delay = scheduled - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            begin = time.monotonic()
            try:
                image = decode(read(camera))
            except Exception:
                return stamp(datetime.now(LOCAL)), None, "capture_unavailable"
            at = stamp(datetime.now(LOCAL))
            if time.monotonic() - begin > interval:
                return at, None, "slow_snapshot"
            return at, image, "ok"

        # One bounded, staggered round at a time. Only CPU-side fetch/decode is concurrent.
        # Inference, tracking and SQLite writes stay on the main thread.
        with ThreadPoolExecutor(max_workers=min(3, len(workers)), thread_name_prefix="warehouse-snapshot") as pool:
            while max_cycles is None or cycles < max_cycles:
                begin = time.monotonic()
                tasks = {
                    pool.submit(fetch, w.camera.camera, begin + i * interval / len(workers)): w
                    for i, w in enumerate(workers)
                }
                for task in as_completed(tasks):
                    worker = tasks[task]
                    at, image, state = task.result()
                    if image is None:
                        failures += 1
                        worker.gap(at)
                        if notify:
                            notify({"camera": worker.camera.camera, "state": state})
                    else:
                        worker.observe(image, at, worker.cursor + 1)
                        samples += 1
                cycles += 1
                if notify and (cycles == 1 or cycles % 30 == 0):
                    notify(
                        {
                            "cycles": cycles,
                            "processed": samples,
                            "failed": failures,
                            "new_events": sum(w.new_events for w in workers),
                        }
                    )
                if max_cycles is None or cycles < max_cycles:
                    time.sleep(max(0, interval - (time.monotonic() - begin)))
        return {
            "cycles": cycles,
            "processed": samples,
            "failed": failures,
            "new_events": sum(w.new_events for w in workers),
        }


def mark(
    database: Path,
    site: Site,
    camera: int,
    image: Path,
    at: str,
    box: tuple[float, ...],
    *,
    kind: str = "last_seen",
    osd: str | None = None,
    keep: int = 1024,
) -> str:
    """Record a manually located visual observation. Binding a shipment is a separate explicit action."""
    if camera not in site.cameras or kind not in KINDS - {"gap"}:
        raise ValueError("机位或候选事件种类无效")
    if not 1 <= keep <= 50_000:
        raise ValueError("本地证据图保留数量超出范围")
    item = Detection(box, "cargo")
    normalized = stamp(at)
    raw_clock = stamp(osd) if osd is not None else None
    frame = load_jpeg(image)
    x, _, u, v = item.box
    position = site.cameras[camera].locate(((x + u) / 2, v))
    frame_id = reference("frame", "manual", camera, normalized, digest(image))
    track_id = reference("mark", frame_id, item.box, site.revision)
    event_id = reference("event", track_id, kind, raw_clock)
    event = {
        "event_id": event_id,
        "camera": camera,
        "track_id": track_id,
        "observed_at": normalized,
        "kind": kind,
        "zone_candidates": list(position.candidates),
        "association": "candidate",
        "code": None,
        "pallet_id": None,
        "evidence_ref": frame_id,
    }
    with journal(database) as db, db:
        append(
            db,
            event,
            local={
                "box": list(box),
                "category": "cargo",
                "detector": "manual",
                "site_revision": site.revision,
                "osd": raw_clock,
                "regions": list(position.labels),
                "boundary": position.boundary,
            },
            jpeg=preview(frame),
        )
        trim_thumbnails(db, keep)
    return event_id
