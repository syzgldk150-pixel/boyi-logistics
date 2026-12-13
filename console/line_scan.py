"""Colour-preserving deskew and bounded image decoding for handheld cameras."""

from __future__ import annotations

from io import BytesIO
from threading import BoundedSemaphore

import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError

from console.line_import import LineError

PROCESSING = BoundedSemaphore(1)


def validate(content, *, crop=False):
    try:
        with Image.open(BytesIO(content), formats=["JPEG"]) as image:
            w, h = image.size
            if w * h > (3_000_000 if crop else 25_000_000) or min(w, h) < 12:
                raise LineError("图片尺寸不合适，请调整相机后重拍。")
            image.draft("RGB", (640, 640))
            image.load()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise LineError("照片无法读取，请重拍。") from exc


def detect(image):
    height, width = image.shape[:2]
    small = cv2.resize(image, (round(width * 900 / max(width, height)), round(height * 900 / max(width, height))))
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 35, 105)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:15]:
        if cv2.contourArea(c) < gray.size * 0.2:
            break
        poly = cv2.approxPolyDP(c, 0.025 * cv2.arcLength(c, True), True)
        if len(poly) == 4 and cv2.isContourConvex(poly):
            points = poly.reshape(4, 2) / [small.shape[1], small.shape[0]]
            center = points.mean(axis=0)
            points = points[np.argsort(np.arctan2(*(points - center).T[::-1]))]
            return np.roll(points, -np.argmin(points.sum(axis=1)), axis=0).tolist()
    return None


def process(content, corners=None, rotation=0):
    validate(content)
    with PROCESSING:
        image = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise LineError("原图不完整，请重拍。")
        h, w = image.shape[:2]
        if max(h, w) > 3200:
            factor = 3200 / max(h, w)
            image = cv2.resize(image, (round(w * factor), round(h * factor)), interpolation=cv2.INTER_AREA)
            h, w = image.shape[:2]
        points = corners if corners is not None else detect(image)
        if points is None:
            return None, None
        p = np.array(points, dtype=np.float32)
        if (
            p.shape != (4, 2)
            or not np.isfinite(p).all()
            or p.min() < 0
            or p.max() > 1
            or not cv2.isContourConvex(p)
            or cv2.contourArea(p, oriented=True) < 0.025
        ):
            raise LineError("请按左上、右上、右下、左下的顺序调整四角。")
        p *= [w - 1, h - 1]
        sides = np.linalg.norm(p - np.roll(p, -1, axis=0), axis=1)
        a, b = [min(3200, int(max(sides[i], sides[i + 2]))) for i in (0, 1)]
        if min(a, b) < 96 or rotation not in (0, 90, 180, 270):
            raise LineError("裁切区域过小或旋转角度不正确。")
        dest = np.float32([[0, 0], [a - 1, 0], [a - 1, b - 1], [0, b - 1]])
        warped = cv2.warpPerspective(image, cv2.getPerspectiveTransform(p, dest), (a, b))
        del image
        sharp = cv2.addWeighted(warped, 1.3, cv2.GaussianBlur(warped, (0, 0), 1.2), -0.3, 0)
        ok, encoded = cv2.imencode(".jpg", np.rot90(sharp, -rotation // 90), [cv2.IMWRITE_JPEG_QUALITY, 94])
        if not ok:
            raise LineError("扫描图编码失败，请重拍。")
        return points, encoded.tobytes()
