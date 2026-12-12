#!/usr/bin/env python3
"""Generate the small synthetic indoor replay fixture for the spatial ops console.

Author: Angad Gill

The output is a clearly labelled synthetic demo payload in the indoor contract
shape documented in ``docs/indoor-contract.md``. It exists so the Security
console is demonstrable before real replay artifacts land under
``data/indoor_demo/``; regenerating is deterministic (fixed waypoints, no RNG).

Writes the same payload to ``data/indoor_demo/indoor.json`` (preferred source,
served by ``GET /api/indoor``) and ``web/indoor-demo.json`` (bundled fallback).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DURATION_S = 3600
START_LABEL = "09:00"

FLOOR = {"id": "floor-1", "name": "Level 1", "width_m": 36, "height_m": 24, "units": "m"}

CAMERAS = [
    {"id": "cam-entry", "name": "Entrance", "x": 2, "y": 12, "fov_deg": 80, "heading_deg": 90, "range_m": 16},
    {"id": "cam-lobby", "name": "Lobby", "x": 6, "y": 3, "fov_deg": 75, "heading_deg": 180, "range_m": 13},
    {"id": "cam-concourse-n", "name": "Concourse North", "x": 18, "y": 3, "fov_deg": 70, "heading_deg": 170, "range_m": 15},
    {"id": "cam-concourse-s", "name": "Concourse South", "x": 18, "y": 21, "fov_deg": 70, "heading_deg": 350, "range_m": 15},
    {"id": "cam-atrium", "name": "Atrium", "x": 33, "y": 12, "fov_deg": 90, "heading_deg": 270, "range_m": 18},
    {"id": "cam-east", "name": "East Desk", "x": 30, "y": 20, "fov_deg": 60, "heading_deg": 270, "range_m": 12},
]

ZONES = [
    {"id": "zone-lobby", "name": "Lobby", "polygon": [[0, 8], [12, 8], [12, 16], [0, 16]], "measured": True},
    {"id": "zone-concourse-n", "name": "Concourse North", "polygon": [[12, 0], [26, 0], [26, 12], [12, 12]], "measured": True},
    {"id": "zone-concourse-s", "name": "Concourse South", "polygon": [[12, 12], [26, 12], [26, 24], [12, 24]], "measured": True},
    {"id": "zone-atrium", "name": "Atrium", "polygon": [[26, 6], [36, 6], [36, 18], [26, 18]], "measured": True},
    {"id": "zone-service", "name": "Service corridor", "polygon": [[26, 18], [36, 18], [36, 24], [26, 24]], "measured": False},
    {"id": "zone-loading", "name": "Loading bay", "polygon": [[0, 16], [12, 16], [12, 24], [0, 24]], "measured": False},
]

# (track_id, description, waypoints[(t_s, x_m, y_m), ...])
PEOPLE = [
    (
        "p1",
        "person in red jacket walking east through the lobby and concourse",
        [(0, 1, 12), (600, 8, 12), (1200, 13, 10), (1800, 20, 8), (2400, 24, 14), (3000, 30, 12), (3600, 34, 12)],
    ),
    (
        "p2",
        "person carrying a cardboard box near the entrance",
        [(0, 3, 14), (700, 7, 13), (1400, 11, 15), (2200, 10, 10), (2900, 5, 12), (3600, 3, 13)],
    ),
    (
        "p3",
        "person standing still at the east desk",
        [(0, 30, 10), (1200, 30.5, 10.4), (2400, 30.2, 9.8), (3600, 30.4, 10.2)],
    ),
    (
        "p4",
        "person walking north in the concourse",
        [(0, 20, 22), (900, 20, 16), (1800, 19, 9), (2700, 18, 5), (3600, 18, 3)],
    ),
    (
        "p5",
        "person walking north in the concourse beside a colleague",
        [(0, 21.5, 22), (900, 21.5, 16), (1800, 20.5, 9), (2700, 19.5, 5), (3600, 19.5, 3)],
    ),
    (
        "p6",
        "person in a blue top standing near the atrium seats",
        [(0, 28, 15), (1500, 28.5, 14.5), (2400, 29, 13), (3600, 28.5, 12.5)],
    ),
    (
        "p7",
        "person carrying a bag crossing the south concourse",
        [(0, 14, 20), (1100, 18, 19), (2200, 22, 20), (3600, 25, 19)],
    ),
]


def _interp(waypoints, t):
    if t <= waypoints[0][0]:
        return waypoints[0][1], waypoints[0][2]
    for (t0, x0, y0), (t1, x1, y1) in zip(waypoints, waypoints[1:]):
        if t0 <= t <= t1:
            f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            return round(x0 + (x1 - x0) * f, 2), round(y0 + (y1 - y0) * f, 2)
    return waypoints[-1][1], waypoints[-1][2]


def _angle_diff(a, b):
    return abs((a - b + 180) % 360 - 180)


def _camera_for(x, y):
    """Assign the camera whose FOV cone contains the point, else the nearest."""
    best, best_dist = None, None
    for cam in CAMERAS:
        dx, dy = x - cam["x"], y - cam["y"]
        dist = math.hypot(dx, dy)
        heading = math.degrees(math.atan2(dx, -dy))  # compass: 0 = north (-y), clockwise
        if dist <= cam["range_m"] and _angle_diff(heading, cam["heading_deg"]) <= cam["fov_deg"] / 2:
            return cam["id"]
        if best_dist is None or dist < best_dist:
            best, best_dist = cam["id"], dist
    return best


def _in_polygon(x, y, polygon):
    inside = False
    for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
    return inside


def _zone_for(x, y):
    for zone in ZONES:
        if _in_polygon(x, y, zone["polygon"]):
            return zone["id"]
    return None


def build_payload():
    detections = []
    tracks = {}  # track_id -> [(t, x, y)]
    for track_id, _desc, waypoints in PEOPLE:
        points = []
        for t in range(0, DURATION_S + 1, 120):
            x, y = _interp(waypoints, t)
            points.append((t, x, y))
            detections.append(
                {
                    "track_id": track_id,
                    "camera_id": _camera_for(x, y),
                    "t": t,
                    "x": x,
                    "y": y,
                    "zone_id": _zone_for(x, y),
                    "label": "person",
                }
            )
        tracks[track_id] = points

    headcounts = {}
    for zone in ZONES:
        if not zone["measured"]:
            headcounts[zone["id"]] = [{"t": t, "count": None} for t in range(0, DURATION_S + 1, 300)]
            continue
        series = []
        for t in range(0, DURATION_S + 1, 300):
            n = sum(1 for pts in tracks.values() if _in_polygon(*_interp([(p[0], p[1], p[2]) for p in pts], t), zone["polygon"]))
            series.append({"t": t, "count": n})
        headcounts[zone["id"]] = series

    search_index = []
    for idx, (track_id, desc, waypoints) in enumerate(PEOPLE):
        for t in (600, 1800, 3000):
            x, y = _interp(waypoints, t)
            search_index.append(
                {
                    "id": f"search-{track_id}-{t}",
                    "track_id": track_id,
                    "camera_id": _camera_for(x, y),
                    "t": t,
                    "zone_id": _zone_for(x, y),
                    "label": "person",
                    "description": desc,
                }
            )
        _ = idx

    window_start = DURATION_S - 900
    report_zones = []
    for zone in ZONES:
        if not zone["measured"]:
            report_zones.append({"zone_id": zone["id"], "name": zone["name"], "peak": None, "mean": None, "note": "Not measured"})
            continue
        counts = [p["count"] for p in headcounts[zone["id"]] if p["t"] >= window_start and p["count"] is not None]
        report_zones.append(
            {
                "zone_id": zone["id"],
                "name": zone["name"],
                "peak": max(counts) if counts else None,
                "mean": round(sum(counts) / len(counts), 1) if counts else None,
            }
        )

    return {
        "schemaVersion": 1,
        "synthetic": True,
        "label": "Synthetic demo replay — generated fixtures, not live cameras",
        "author": "Angad Gill",
        "floor": FLOOR,
        "timeline": {"start_label": START_LABEL, "duration_s": DURATION_S, "step_s": 120},
        "cameras": CAMERAS,
        "zones": ZONES,
        "detections": detections,
        "headcounts": headcounts,
        "searchIndex": search_index,
        "reid": {
            "threshold": 0.72,
            "candidates": [
                {"from_track": "p1", "to_track": "p2", "similarity": 0.58, "decision": "abstained", "reason": "below the calibrated threshold — different clothing colour"},
                {"from_track": "p4", "to_track": "p5", "similarity": 0.81, "decision": "matched", "reason": "above threshold with a consistent walking pace"},
                {"from_track": "p2", "to_track": "p6", "similarity": 0.63, "decision": "abstained", "reason": "below the calibrated threshold — carried box occludes the torso"},
            ],
        },
        "opsReport15m": {
            "window_label": "09:45–10:00",
            "generated_from": "synthetic demo replay",
            "zones": report_zones,
            "highlights": [
                "Atrium stayed busy through the final quarter hour.",
                "Service corridor and loading bay remain not measured — no counts are reported for them.",
            ],
        },
    }


def main():
    payload = build_payload()
    for rel in ("data/indoor_demo/indoor.json", "web/indoor-demo.json"):
        out = ROOT / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {rel} ({len(payload['detections'])} detections, synthetic)")


if __name__ == "__main__":
    main()
