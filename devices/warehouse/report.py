"""Build an offline, local-only viewer. Every image is embedded, no external origin is contacted."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from .calibration import Site
from .events import _check_database, check_id, encode, get_checkpoint, read_only, stamp

_CATEGORIES = {
    "motion": "画面变化",
    "cargo": "货物候选",
    "forklift": "机械叉车",
    "pallet_truck": "手动搬运车",
    "visible_barcode": "可见条码",
}
_ACTIONS = {
    "pickup": "取托候选",
    "move": "移动",
    "drop": "落货候选",
    "relocate": "再次落位候选",
    "split": "拆托",
    "load": "装车",
    "last_seen": "最后可见",
    "gap": "采样缺口",
}


def _jpg(data: bytes) -> str:
    if not data.startswith(b"\xff\xd8") or len(data) > 1_000_000:
        raise ValueError("复核画面应为不大于 1 MB 的 JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def _study(path: Path, site: Site) -> dict:
    if path.suffix.lower() != ".json" or path.stat().st_size > 2_000_000:
        raise ValueError("请选择本地样本索引")
    data = json.loads(path.read_text("utf-8"))
    if not isinstance(data, dict) or set(data) != {"landmarks", "cameras", "cases", "note"}:
        raise ValueError("样本索引结构无效")

    def embed(item: dict):
        filename = item.get("image")
        if not isinstance(filename, str) or not filename.lower().endswith((".jpg", ".jpeg")):
            raise ValueError("每条样本应指定一张 JPEG")
        frame = (path.parent / filename).resolve(strict=True)
        if not frame.is_relative_to(path.parent.resolve()) or frame.stat().st_size > 1_000_000:
            raise ValueError("样本必须位于索引目录内且不能超过 1 MB")
        item["image"] = _jpg(frame.read_bytes())

    for landmark in data["landmarks"]:
        embed(landmark)
    for camera in data["cameras"]:
        if camera["camera"] not in site.cameras:
            raise ValueError("样本对应机位未在标定中声明")
        embed(camera)
        if camera.get("historical"):
            embed(camera["historical"])
    for case in data["cases"]:
        for frame in case["frames"]:
            if frame["camera"] not in site.cameras:
                raise ValueError("历史画面对应机位未在标定中声明")
            embed(frame)
    return data


def _journal(database: Path, study: dict, site: Site, *, limit: int, evidence: str | None = None) -> None:
    frames = []
    with read_only(database) as db:
        _check_database(db)
        for camera in [] if evidence else site.cameras:
            if any(c["camera"] == camera for c in study["cameras"]):
                continue
            recent = get_checkpoint(db, "view:" + str(camera))
            if recent and recent["site_revision"] == site.revision:
                study["cameras"].append(
                    {
                        "camera": camera,
                        "image": _jpg(base64.b64decode(recent["jpeg"], validate=True)),
                        "note": "本地机位参考图，采样时间 " + recent["at"] + "。只代表该时刻的视野。",
                    }
                )
        if evidence:
            key = check_id(evidence)
            if re.fullmatch("[0-9a-f]{64}", key):
                # The Console gives browser clients a SHA-256 reference, never a local filesystem name.
                db.create_function(
                    "ref_digest",
                    1,
                    lambda s: hashlib.sha256(s.encode("ascii")).hexdigest() if s else None,
                    deterministic=True,
                )
                matches = db.execute(
                    """
                    SELECT id FROM events WHERE ref_digest(id)=?
                    UNION SELECT json_extract(wire,'$.evidence_ref') FROM events
                         WHERE ref_digest(json_extract(wire,'$.evidence_ref'))=?
                """,
                    (key, key),
                ).fetchall()
                if len(matches) != 1:
                    raise ValueError("无法唯一定位该证据摘要")
                key = matches[0][0]
            anchor = db.execute("SELECT wire FROM events WHERE id=?", (key,)).fetchone()
            if anchor:
                anchor = json.loads(anchor[0])
                rows = db.execute(
                    """
                    SELECT wire,local FROM events
                    WHERE json_extract(wire,'$.track_id')=? OR json_extract(wire,'$.evidence_ref')=?
                       OR (json_extract(wire,'$.pallet_id')=? AND code=?) OR id=?
                    ORDER BY (id=?) DESC, seq DESC LIMIT ?
                """,
                    (
                        anchor["track_id"],
                        anchor.get("evidence_ref"),
                        anchor.get("pallet_id"),
                        anchor.get("code"),
                        key,
                        key,
                        limit,
                    ),
                )
            else:
                # The same image can contain several objects. A frame reference never singles one out.
                rows = db.execute(
                    "SELECT wire,local FROM events WHERE json_extract(wire,'$.evidence_ref')=? "
                    "ORDER BY seq DESC LIMIT ?",
                    (key, limit),
                ).fetchall()
                if not rows:
                    raise ValueError("未找到该事件或证据引用")
        else:
            rows = db.execute("SELECT wire,local FROM events ORDER BY seq DESC LIMIT ?", (limit,))
        for wire, details in rows:
            event, local = json.loads(wire), json.loads(details)
            frame = {}
            camera = event["camera"]
            ref = event.get("evidence_ref")
            if ref:
                cached = db.execute("SELECT jpeg FROM samples WHERE ref=?", (ref,)).fetchone()
                if cached:
                    frame["image"] = _jpg(cached[0])
            if (
                "image" in frame
                and local.get("site_revision") == site.revision
                and camera in site.cameras
                and not any(i["camera"] == camera for i in study["cameras"])
            ):
                study["cameras"].append({"camera": camera, "image": frame["image"], "note": "取自本地事件缩略图"})
            if local.get("box"):
                frame["boxes"] = [
                    {
                        "box": local["box"],
                        "label": _CATEGORIES.get(local.get("category"), "目标"),
                        "human": local.get("detector") == "manual" or "reviewed_from" in local,
                    }
                ]
            zones = " / ".join(event["zone_candidates"]) or "落区待确认"
            kind = _ACTIONS[event["kind"]]
            if "reviewed_from" in local:
                kind = kind.removesuffix("候选") + " · 已人工核对"
            elif event["association"] == "candidate":
                kind += " · 待复核"
            description = [zones, _CATEGORIES.get(local.get("category"), "")]
            if local.get("site_revision") and local["site_revision"] != site.revision:
                description.append("使用了另一版机位标定，位置仅供回看")
            if local.get("last_visible"):
                kind = "失去可见证据"
                description.append("该目标最后可见于 " + local["last_visible"] + "，当前画面无法继续确认")
            if local.get("osd"):
                frame["osd"] = local["osd"]
            if local.get("detector") == "manual":
                description.append("人工标框")
            if local.get("match"):
                description.append("局部图像相关值 " + format(local["match"]["best"], ".3f"))
            if local.get("boundary"):
                description.append("交界范围")
            if local.get("transition_candidates"):
                description.append("有相邻机位线索，身份尚未确认")
                frame["neighbors"] = local["transition_candidates"]
            if local.get("previous_sample"):
                description.append("上次采样 " + local["previous_sample"])
            if local.get("reason"):
                description.append(
                    {
                        "capture_unavailable": "读取失败或快照超时",
                        "scene_changed": "机位或照明突变",
                        "sample_gap": "画面时间不连续",
                    }.get(local["reason"], "未获取画面")
                )
            frame.update(
                camera=camera,
                at=event["observed_at"],
                title=kind,
                event=event["event_id"],
                evidence=ref,
                track=event["track_id"],
                note=" · ".join(item for item in description if item),
            )
            frames.append(frame)
    if frames:
        study["cases"].insert(0, {"name": "本地事件", "frames": sorted(frames, key=lambda row: row["at"])})
    if not study["note"]:
        scope = "当前证据及相关的 " if evidence else "最近写入的 "
        study["note"] = "仅显示" + scope + str(len(frames)) + " 条记录。未将条码字段导出为文字，原图中可能含标签。"


def write_exclusive(output: Path, text: str) -> None:
    import os

    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)


def _coverage(path: Path) -> list[dict]:
    """Only expose aggregate coverage and gap clocks, never arbitrary index fields or activity labels."""
    if path.suffix.lower() != ".json" or path.stat().st_size > 16_000_000:
        raise ValueError("活动覆盖文件格式或大小无效")
    data = json.loads(path.read_text("utf-8"))
    windows = data if isinstance(data, list) else [data]
    if not 1 <= len(windows) <= 12:
        raise ValueError("每份报告最多包含十二段活动时窗")
    result = []
    for window in windows:
        start, end = stamp(window["from"]), stamp(window["to"])
        if start >= end or not isinstance(window["cameras"], list) or len(window["cameras"]) != 7:
            raise ValueError("缺少完整的七路覆盖和缺口清单")
        views = []
        for expected, row in enumerate(window["cameras"], start=1):
            count = row["coverage_segments"]
            if (
                type(count) is not int
                or count < 0
                or type(row["motion_count"]) is not int
                or row["motion_count"] < 0
                or type(row["camera"]) is not int
                or row["camera"] != expected
            ):
                raise ValueError("覆盖数据中的机位或计数无效")
            gaps = []
            for a, b in row["gaps"]:
                left, right = stamp(a), stamp(b)
                if not start <= left < right <= end:
                    raise ValueError("覆盖缺口越过查询范围")
                gaps.append([left, right])
            views.append(
                {"camera": expected, "coverage_segments": count, "motion_count": row["motion_count"], "gaps": gaps}
            )
        result.append({"from": start, "to": end, "cameras": views})
    return result


def render_report(
    site: Site,
    output: Path,
    *,
    study: Path | None = None,
    database: Path | None = None,
    limit: int = 60,
    evidence: str | None = None,
    coverage: Path | None = None,
) -> dict:
    if output.suffix.lower() != ".html" or not 1 <= limit <= 200:
        raise ValueError("请选择 HTML 输出并限制为 1 至 200 条事件")
    view = _study(study, site) if study else {"landmarks": [], "cameras": [], "cases": [], "note": ""}
    if evidence and not database:
        raise ValueError("按证据查询需要指定本地事件库")
    if database:
        _journal(database, view, site, limit=limit, evidence=evidence)
    view["coverage"] = _coverage(coverage) if coverage else []
    if not view["cameras"] and not view["cases"] and not view["landmarks"] and not view["coverage"]:
        raise ValueError("无可供复核的本地画面或记录")
    data = encode({"site": site.document, "study": view}).replace("<", "\\u003c").replace(">", "\\u003e")
    template = Path(__file__).with_name("viewer.html").read_text("utf-8")
    write_exclusive(output, template.replace("{{WAREHOUSE_VIEW_DATA}}", data))
    return {
        "landmarks": len(view["landmarks"]),
        "views": len(view["cameras"]),
        "observations": sum(len(case["frames"]) for case in view["cases"]),
    }
