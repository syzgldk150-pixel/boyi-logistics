"""Completely synthetic fixtures. No network, user data, recorder, or local model required."""

from __future__ import annotations

import pytest

from devices.warehouse.calibration import Site


@pytest.fixture
def site():
    def rectangle(label, role, left, right, *, top=0.1, bottom=0.9, station=None):
        return {
            "label": label,
            "role": role,
            "margin": 0.03,
            "station": station,
            "polygon": [[left, top], [right, top], [right, bottom], [left, bottom]],
        }

    return Site.parse(
        {
            "schema_version": 1,
            "cameras": [
                {
                    "camera": 1,
                    "label": "虚构卸车口",
                    "neighbors": [2],
                    "blind_spots": ["立柱背后"],
                    "regions": [
                        rectangle("临时卸货口", "unload", 0.01, 0.25),
                        rectangle("甲牌下", "storage", 0.25, 0.55, station="演示甲"),
                        rectangle("乙牌下", "storage", 0.55, 0.85, station="演示乙"),
                        rectangle("立柱背侧", "blind", 0.68, 0.80, top=0.35, bottom=0.65),
                        rectangle("车侧", "loading", 0.86, 0.99),
                    ],
                },
                {"camera": 2, "label": "虚构通道", "neighbors": [1], "regions": [], "blind_spots": []},
                {"camera": 3, "label": "不相邻机位", "neighbors": [], "regions": [], "blind_spots": []},
            ],
        }
    )


@pytest.fixture
def event():
    return {
        "event_id": "ev:demo",
        "track_id": "track:demo",
        "camera": 1,
        "kind": "drop",
        "observed_at": "2026-01-01T03:00:01+08:00",
        "zone_candidates": ["演示甲"],
        "association": "candidate",
        "code": None,
        "pallet_id": None,
        "evidence_ref": "frame:demo",
    }
