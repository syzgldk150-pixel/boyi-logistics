"""Normalized image-space ground regions. Membership near edges never forces a single zone."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from math import hypot, isfinite
from pathlib import Path

from .events import encode, reference

Point = tuple[float, float]
ROLES = {"unload", "aisle", "storage", "loading", "blind"}


def number(value: int | float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not isfinite(value)
        or not minimum <= value <= maximum
    ):
        raise ValueError("数值或坐标超出标定范围")
    return float(value)


def name(value: str) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 40
        or value.strip() != value
        or not value.isprintable()
        or "/" in value
        or "\\" in value
    ):
        raise ValueError("库区与机位名称应为 1 至 40 个可显示字符")
    return value


def point(p: list | tuple) -> Point:
    if not isinstance(p, (list, tuple)) or len(p) != 2:
        raise ValueError("点坐标应为 [x,y]")
    return number(p[0]), number(p[1])


def _orientation(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _distance(p: Point, a: Point, b: Point) -> float:
    x, y = p
    dx, dy = b[0] - a[0], b[1] - a[1]
    factor = ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)
    k = max(0.0, min(1.0, factor))
    return hypot(x - a[0] - k * dx, y - a[1] - k * dy)


def _intersects(a: Point, b: Point, c: Point, d: Point) -> bool:
    return min(_distance(c, a, b), _distance(d, a, b), _distance(a, c, d), _distance(b, c, d)) < 1e-9 or (
        _orientation(a, b, c) * _orientation(a, b, d) < 0 and _orientation(c, d, a) * _orientation(c, d, b) < 0
    )


@dataclass(frozen=True)
class Region:
    label: str
    role: str
    polygon: tuple[Point, ...]
    margin: float
    # Unverified outline or generic storage area is local context, never a named delivery zone.
    station: str | None = None

    @classmethod
    def parse(cls, data: dict) -> "Region":
        if (
            not isinstance(data, dict)
            or set(data) - {"label", "role", "polygon", "margin", "station"}
            or not isinstance(data.get("polygon"), list)
            or not 3 <= len(data["polygon"]) <= 64
            or data.get("role") not in ROLES
        ):
            raise ValueError("标定区域缺少角色、名称或有效多边形")
        polygon = tuple(point(p) for p in data["polygon"])
        if len(set(polygon)) != len(polygon):
            raise ValueError("多边形不能有重复顶点")
        edges = list(zip(polygon, polygon[1:] + polygon[:1]))
        if abs(sum(a[0] * b[1] - a[1] * b[0] for a, b in edges)) < 1e-6:
            raise ValueError("多边形面积不足")
        for i, (a, b) in enumerate(edges):
            for c, d in edges[i + 1 :]:
                if b != c and a != d and _intersects(a, b, c, d):
                    raise ValueError("标定多边形不能自相交")
        station = data.get("station")
        if station is not None:
            if data["role"] != "storage":
                raise ValueError("只有已核对的堆货范围可设置目的网点")
            station = name(station)
        return cls(name(data.get("label")), data["role"], polygon, number(data.get("margin"), 0, 0.25), station)

    def relation(self, p: Point) -> tuple[bool, bool]:
        x, y = p
        inside = False
        distance = 2.0
        for a, b in zip(self.polygon, self.polygon[1:] + self.polygon[:1]):
            if (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
                inside = not inside
            distance = min(distance, _distance(p, a, b))
        return inside or distance <= 1e-9, distance <= self.margin + 1e-9


@dataclass(frozen=True)
class Position:
    labels: tuple[str, ...]
    roles: frozenset[str]
    candidates: tuple[str, ...]
    boundary: bool


@dataclass(frozen=True)
class Camera:
    camera: int
    label: str
    neighbors: tuple[int, ...]
    regions: tuple[Region, ...]
    blind_spots: tuple[str, ...] = field(default_factory=tuple)

    def locate(self, foot: Point) -> Position:
        foot = point(foot)
        roles: set[str] = set()
        labels: list[str] = []
        candidates: list[str] = []
        boundary = False
        for region in self.regions:
            inside, edge = region.relation(foot)
            if inside:
                labels.append(region.label)
                roles.add(region.role)
            if region.station and (inside or edge):
                boundary |= edge
                if region.station not in candidates:
                    candidates.append(region.station)
        # One fuzzy edge without a calibrated neighbor is not a unique position either.
        if (
            "blind" in roles
            or (candidates and roles & {"aisle", "loading", "unload"})
            or (boundary and len(candidates) == 1)
            or len(candidates) > 8
        ):
            candidates = []
            boundary = True
        return Position(tuple(labels), frozenset(roles), tuple(candidates), boundary or len(candidates) > 1)


@dataclass(frozen=True)
class Site:
    cameras: dict[int, Camera]
    revision: str
    document: dict

    @classmethod
    def load(cls, path: str | Path) -> "Site":
        path = Path(path)
        if path.suffix.lower() != ".json" or path.stat().st_size > 512_000:
            raise ValueError("请选择本地库区标定 JSON 文件")
        return cls.parse(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def parse(cls, data: dict) -> "Site":
        if (
            not isinstance(data, dict)
            or set(data) != {"schema_version", "cameras"}
            or type(data["schema_version"]) is not int
            or data["schema_version"] != 1
            or not isinstance(data["cameras"], list)
            or not 1 <= len(data["cameras"]) <= 7
        ):
            raise ValueError("库区标定应使用版本 1 并提供一至七路机位")
        cameras = {}
        for c in data["cameras"]:
            if not isinstance(c, dict) or set(c) != {"camera", "label", "neighbors", "regions", "blind_spots"}:
                raise ValueError("机位字段无效")
            ch = c["camera"]
            if type(ch) is not int or not 1 <= ch <= 7 or ch in cameras:
                raise ValueError("机位编号重复或超出范围")
            neighbors = c["neighbors"]
            if (
                not isinstance(neighbors, list)
                or any(type(x) is not int or not 1 <= x <= 7 or x == ch for x in neighbors)
                or len(set(neighbors)) != len(neighbors)
            ):
                raise ValueError("相邻机位列表无效")
            if not isinstance(c["regions"], list) or len(c["regions"]) > 64 or not isinstance(c["blind_spots"], list):
                raise ValueError("机位区域和盲区应为列表")
            regions = tuple(Region.parse(r) for r in c["regions"])
            if len({r.label for r in regions}) != len(regions):
                raise ValueError("同机位的区域名称不能重复")
            cameras[ch] = Camera(
                ch, name(c["label"]), tuple(neighbors), regions, tuple(name(n) for n in c["blind_spots"])
            )
        if any(n not in cameras for c in cameras.values() for n in c.neighbors):
            raise ValueError("相邻机位未在标定文件中声明")
        return cls(cameras, reference("site", data), json.loads(encode(data)))
