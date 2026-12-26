"""Optional local inference. All heavyweight / device-specific imports are lazy."""

from __future__ import annotations

import base64
import os
from pathlib import Path

from .calibration import number
from .events import CODE
from .tracking import Detection, _iou

_CATEGORIES = (
    ("forklift", "forklift"),
    ("hand pallet truck", "pallet_truck"),
    ("pallet of boxes", "cargo"),
    ("large wrapped bundle", "cargo"),
)


def preview(image, width: int = 720) -> bytes:
    import cv2

    h, w = image.shape[:2]
    if w > width:
        image = cv2.resize(image, (width, round(width * h / w)), interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 78])
    if not ok:
        raise ValueError("无法保存证据缩略图")
    return data.tobytes()


def decode(data: bytes):
    import cv2
    import numpy as np

    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.shape[0] < 24 or image.shape[1] < 32:
        raise ValueError("机位画面不可解码")
    return image


def _appearance(frame, box: tuple[int, int, int, int]) -> tuple[float, ...]:
    import cv2
    import numpy as np

    x, y, u, v = box
    roi = frame[y:v, x:u]
    if not roi.size:
        return ()
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    # Achromatic cargo still needs lightness bins, not just a hue histogram.
    hist = cv2.calcHist([hsv], [0, 1, 2], None, [8, 3, 3], [0, 180, 0, 256, 0, 256]).ravel()
    return tuple(round(float(f), 6) for f in hist / np.sum(hist))


def _normalized(frame, xyxy, category: str, score: float | None) -> Detection | None:
    h, w = frame.shape[:2]
    x, y, u, v = [max(0, min(size, round(k))) for k, size in zip(xyxy, (w, h, w, h))]
    if u - x < 5 or v - y < 5:
        return None
    return Detection((x / w, y / h, u / w, v / h), category, score, _appearance(frame, (x, y, u, v)))


class SceneChanged(ValueError):
    """Large changes in illumination or viewpoint invalidate motion-only continuity."""


class MotionDetector:
    """Motion-only mode cannot assert that a moving blob is a package or a completed delivery."""

    label = "motion"

    def __init__(self, state: str | None = None):
        import numpy as np

        self.grey = (
            np.frombuffer(base64.b64decode(state, validate=True), np.uint8).reshape((180, 320)) if state else None
        )

    def snapshot(self) -> str | None:
        return base64.b64encode(self.grey.tobytes()).decode("ascii") if self.grey is not None else None

    def detect(self, frame) -> list[Detection]:
        import cv2
        import numpy as np

        before = self.grey
        self.grey = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY), (5, 5), 0)
        if before is None:
            return []
        diff = self.grey.astype(np.int16) - before
        mask = (np.abs(diff - np.median(diff)) > 22).astype(np.uint8)
        mask[:18] = 0  # fixed-camera clock
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 15), np.uint8))
        if cv2.countNonZero(mask) > mask.size * 0.65:
            raise SceneChanged("大范围画面改变，需要复核机位或照明")
        h, w = frame.shape[:2]
        result = []
        for x, y, u, v, area in cv2.connectedComponentsWithStats(mask, connectivity=8)[2][1:]:
            if area < 55 or u < 5 or v < 5:
                continue
            box = (x * w / 320, y * h / 180, (x + u) * w / 320, (y + v) * h / 180)
            item = _normalized(frame, box, "motion", None)
            if item:
                result.append(item)
        return result


class CargoDetector:
    """Offline YOLOE with an explicit, trusted local weights pair. Never requests a model by name."""

    label = "yoloe"

    def __init__(self, weights: Path, text_weights: Path, *, device: str, cache: Path, threshold: float = 0.24):
        for path, suffix in ((weights, ".pt"), (text_weights, ".ts")):
            if not path.is_file() or path.suffix.lower() != suffix:
                raise ValueError("缺少本机已验证的视觉或文本模型")
        if device not in ("cpu", "cuda:0"):
            raise ValueError("请选择 cpu 或 cuda:0")
        self.threshold = number(threshold, 0.01, 1)
        # The explicit device worker owns this process; do not touch any user's library settings.
        cache.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.environ.update(
            YOLO_AUTOINSTALL="false",
            YOLO_OFFLINE="true",
            YOLO_CONFIG_DIR=str(cache.resolve()),
            MPLCONFIGDIR=str((cache / "matplotlib").resolve()),
        )
        from importlib.util import find_spec

        if any(find_spec(module) is None for module in ("torch", "ultralytics", "clip")):
            raise ValueError("需要预装本地视觉模型和文本编码依赖，不自动下载安装")
        import torch
        from ultralytics import YOLOE
        from ultralytics.nn.text_model import MobileCLIPTS

        if device == "cuda:0" and not torch.cuda.is_available():
            raise ValueError("已指定 CUDA，当前环境不可用")
        self.device = device
        detector = YOLOE(str(weights.resolve(strict=True)))
        detector.to(torch.device(device))
        labels = [label for label, _ in _CATEGORIES]
        detector.model.clip_model = MobileCLIPTS(torch.device(device), weight=str(text_weights.resolve(strict=True)))
        embedding = detector.model.get_text_pe(labels, cache_clip_model=True)
        detector.set_classes(labels, embedding)
        self.model = detector

    def detect(self, frame) -> list[Detection]:
        result = []
        prediction = self.model.predict(
            frame, device=self.device, conf=self.threshold, imgsz=832, verbose=False, save=False, max_det=96
        )[0].boxes
        for cls, score, bounds in zip(prediction.cls.tolist(), prediction.conf.tolist(), prediction.xyxy.tolist()):
            category = _CATEGORIES[int(cls)][1]
            obs = _normalized(frame, bounds, category, round(score, 5))
            if obs and not any(_iou(obs.box, old.box) > 0.68 for old in result):
                result.append(obs)
        return result


class LabelReader:
    """Return only exact, explicitly supplied waybill matches visible in the current frame."""

    def __init__(self, allowed: set[str]):
        if not allowed or any(not CODE.fullmatch(x) for x in allowed):
            raise ValueError("允许核对的条码清单为空或格式无效")
        import cv2

        self.allowed = allowed
        self.qr = cv2.QRCodeDetector()
        self.barcode = cv2.barcode_BarcodeDetector()

    def read(self, frame) -> dict[str, tuple[float, float, float, float]]:
        import cv2

        h, w = frame.shape[:2]
        found = {}
        ambiguous = set()
        for reader in (self.qr, self.barcode):
            try:
                detected, values, corners, _ = reader.detectAndDecodeMulti(frame)
            except cv2.error as exc:
                raise ValueError("条码解码失败") from exc
            if not detected or corners is None:
                continue
            for value, polygon in zip(values, corners):
                if value not in self.allowed:
                    continue
                if value in found:
                    ambiguous.add(value)
                x, y, dx, dy = cv2.boundingRect(polygon)
                found[value] = (x / w, y / h, min(1.0, (x + dx) / w), min(1.0, (y + dy) / h))
        return {key: value for key, value in found.items() if key not in ambiguous}


class TemplateDetector:
    """Re-find a manually selected crop in one fixed view. Similarity is never a shipment identity."""

    label = "template"

    def __init__(self, reference_frame, box, *, threshold: float = 0.7, separation: float = 0.1):
        import cv2

        self.threshold = number(threshold, 0.01, 1)
        self.separation = number(separation, 0.01, 1)
        self.shape = reference_frame.shape[:2]
        height, width = self.shape
        bounds = Detection(tuple(box), "cargo").box
        self.x, self.y, u, v = [round(a * b) for a, b in zip(bounds, (width, height, width, height))]
        self.w, self.h = u - self.x, v - self.y
        if min(self.w, self.h) < 16 or self.w > width * 0.65 or self.h > height * 0.65:
            raise ValueError("请在同机位原始尺寸画面上框选足够清晰的局部货物")
        self.template = cv2.cvtColor(reference_frame[self.y : v, self.x : u], cv2.COLOR_BGR2GRAY)
        if self.template.std() < 8:
            raise ValueError("选框缺乏可辨认纹理，请重新框选")
        self.scores: dict = {}

    def detect(self, frame) -> list[Detection]:
        import cv2

        if frame.shape[:2] != self.shape:
            raise ValueError("参考图和录像的分辨率必须相同，请核对机位")
        grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        result = cv2.matchTemplate(grey, self.template, cv2.TM_CCOEFF_NORMED)
        fixed = float(result[self.y, self.x])
        _, best, _, (x, y) = cv2.minMaxLoc(result)
        rx, ry = self.w // 2, self.h // 2
        # Exclude translations of the same peak before checking for a second plausible object.
        result[max(0, y - ry) : y + ry + 1, max(0, x - rx) : x + rx + 1] = -1
        second = float(result.max())
        self.scores = {"fixed": round(fixed, 5), "best": round(best, 5), "second": round(second, 5)}
        if best < self.threshold or best - second < self.separation:
            return []
        item = _normalized(frame, (x, y, x + self.w, y + self.h), "cargo", min(1.0, round(best, 5)))
        return [item] if item else []


def load_jpeg(path: Path):
    if path.suffix.lower() not in {".jpeg", ".jpg"} or not path.is_file() or path.stat().st_size > 12_000_000:
        raise ValueError("请选择本机不超过 12 MB 的 JPEG 原图")
    return decode(path.read_bytes())
