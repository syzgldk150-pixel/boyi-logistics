"""Extract operator-identified sign frames from a walk-through without tracking a moving camera."""

from __future__ import annotations

import json
from pathlib import Path

from .calibration import Site, name, number
from .events import encode
from .report import write_exclusive
from .vision import preview


def sign_boxes(frame) -> list[list[float]]:
    """Suggest blue sign rectangles for manual comparison. Color alone never assigns a station."""
    import cv2
    import numpy as np

    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (97, 40, 30), (135, 255, 255))
    kernel = np.ones((max(2, h // 200), max(2, w // 90)), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    boxes = []
    for x, y, width, height, area in cv2.connectedComponentsWithStats(mask, connectivity=8)[2][1:]:
        if (
            width < w * 0.035
            or height < h * 0.015
            or width > w * 0.55
            or height > h * 0.35
            or not 0.55 < width / height < 6
            or area < width * height * 0.22
        ):
            continue
        boxes.append([float(x / w), float(y / h), float((x + width) / w), float((y + height) / h)])
    return boxes


def _extract(video: Path, points: list[dict], target: Path, site: Site) -> list[dict]:
    import cv2

    if not video.is_file() or video.suffix.lower() not in {".mp4", ".mov", ".m4v", ".avi", ".mkv"}:
        raise ValueError("请选择本地巡拍录像")
    if not isinstance(points, list) or not 1 <= len(points) <= 100:
        raise ValueError("巡拍地标应为 1 至 100 条")
    cap = cv2.VideoCapture(str(video.resolve()))
    result = []
    try:
        if not cap.isOpened():
            raise ValueError("无法打开巡拍录像")
        for i, row in enumerate(points):
            if (
                not isinstance(row, dict)
                or set(row) != {"name", "time_s", "group", "note", "cameras", "center"}
                or not isinstance(row["cameras"], list)
                or any(type(c) is not int or c not in site.cameras for c in row["cameras"])
                or not isinstance(row["note"], str)
                or len(row["note"]) > 500
                or not isinstance(row["center"], list)
                or len(row["center"]) != 2
            ):
                raise ValueError("巡拍地标字段或机位引用无效")
            t = number(row["time_s"], 0, 86400)
            cx, cy = (number(v) for v in row["center"])
            if not cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000):
                raise ValueError("无法定位巡拍时刻")
            ok, frame = cap.read()
            actual = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not ok or not 0 <= actual or abs(t - actual) > 0.25:
                raise ValueError("巡拍时刻不可复核，请核对时间戳")
            boxes = [box for box in sign_boxes(frame) if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]]
            if len(boxes) != 1:
                raise ValueError("第 " + str(i + 1) + " 个地标无法唯一定位到蓝色标牌，请换清晰帧或调整中心点")
            # Keep context on both sides of the sign, and omit unrelated foreground as far as practical.
            h, w = frame.shape[:2]
            a, b, u, v = boxes[0]
            top, bottom = (
                max(0, min(int((b + v) * h / 2 - w * 0.36), int(b * h))),
                min(h, max(int((b + v) * h / 2 + w * 0.36), int(v * h) + 1)),
            )
            image = "sign-" + str(i + 1).zfill(2) + ".jpg"
            with (target / image).open("xb") as out:
                out.write(preview(frame[top:bottom], 880))
            label = name(row["name"])
            result.append(
                {
                    "name": label,
                    "group": name(row["group"]),
                    "note": row["note"],
                    "cameras": row["cameras"],
                    "time": f"{int(actual // 60):02d}:{actual % 60:04.1f}",
                    "pts_seconds": round(actual, 4),
                    "image": image,
                    "boxes": [
                        {
                            "label": label,
                            "human": True,
                            "box": [a, (b * h - top) / (bottom - top), u, (v * h - top) / (bottom - top)],
                        }
                    ],
                }
            )
    finally:
        cap.release()
    return result


def survey(video: Path, annotations: Path, target: Path, site: Site) -> dict:
    if annotations.suffix.lower() != ".json" or annotations.stat().st_size > 512_000:
        raise ValueError("请选择本地巡拍标注 JSON 文件")
    points = json.loads(annotations.read_text("utf-8"))
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    landmarks = _extract(video, points, target, site)
    study = {
        "landmarks": landmarks,
        "cameras": [],
        "cases": [],
        "note": "巡拍标牌按现场复核顺序排列。机位覆盖需另行标定。位置示意不表示实际距离。",
    }
    write_exclusive(target / "study.json", encode(study))
    return {"landmarks": len(landmarks)}
