"""Indoor replay payload loader for the Security console.

Author: Angad Gill

Preferred source is the replay artifact at ``data/indoor_demo/indoor.json``
(written by the benchmark/replay worker). When that file is absent the bundled
synthetic demo at ``web/indoor-demo.json`` is served instead, so the console is
demonstrable on its own. Swapping in real artifacts needs no UI change: drop
the real file in place and it is picked up on the next request.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from pipeline.indoor import build_ops_report, group_track_points, people_at, zone_for_point

DATA_INDOOR = Path("data") / "indoor_demo" / "indoor.json"
WEB_INDOOR_FALLBACK = Path("web") / "indoor-demo.json"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_indoor_payload(data_path: Path | None = None, fallback_path: Path | None = None):
    """Return the indoor payload dict, preferring the replay artifact."""
    data_path = data_path or DATA_INDOOR
    fallback_path = fallback_path or WEB_INDOOR_FALLBACK
    payload = _read_json(data_path)
    if isinstance(payload, dict) and payload.get("cameras"):
        payload.setdefault("source", "data/indoor_demo/indoor.json")
        return payload
    payload = _read_json(fallback_path)
    if isinstance(payload, dict) and payload.get("cameras"):
        payload.setdefault("source", "web/indoor-demo.json (bundled synthetic fallback)")
        return payload
    return {
        "synthetic": True,
        "label": "No indoor replay artifact found",
        "source": None,
        "floor": {"id": "floor-1", "name": "Level 1", "width_m": 36, "height_m": 24},
        "cameras": [],
        "zones": [],
        "detections": [],
        "headcounts": {},
        "searchIndex": [],
        "reid": {"threshold": 0.72, "candidates": []},
        "opsReport15m": None,
        "timeline": {"duration_s": 3600, "start_label": "09:00"},
    }


def indoor_payload(data_path: Path | None = None, fallback_path: Path | None = None) -> dict:
    """The full indoor payload (console shape plus backend extras)."""
    return load_indoor_payload(data_path, fallback_path)


def indoor_sites(payload: dict) -> dict:
    """Site summaries for the calibrated indoor mode."""
    floor = payload.get("floor") or {}
    site = payload.get("site") or {}
    return {
        "sites": [
            {
                "id": site.get("id") or floor.get("id") or "indoor-1",
                "name": site.get("name") or floor.get("name") or "Indoor site",
                "units": "m",
                "synthetic": bool(payload.get("synthetic")),
                "label": payload.get("label"),
                "floor": floor,
                "timeline": payload.get("timeline") or {},
                "camera_count": len(payload.get("cameras") or []),
                "zone_count": len(payload.get("zones") or []),
                "zones_not_measured": [
                    z.get("id") for z in (payload.get("zones") or []) if not z.get("measured", True)
                ],
                "provenance": site.get("provenance"),
                "source": payload.get("source"),
            }
        ]
    }


def indoor_plan(payload: dict) -> dict:
    """Floor plan: cameras with metre positions/FOV cones and zone polygons."""
    return {
        "site": payload.get("site") or {},
        "floor": payload.get("floor") or {},
        "timeline": payload.get("timeline") or {},
        "synthetic": bool(payload.get("synthetic")),
        "label": payload.get("label"),
        "cameras": payload.get("cameras") or [],
        "zones": payload.get("zones") or [],
    }


def indoor_people(payload: dict, at_s: float) -> dict:
    tracks = group_track_points(payload.get("detections") or [])
    people = people_at(tracks, at_s)
    zones = payload.get("zones") or []
    for person in people:
        zid = zone_for_point(zones, person["x_m"], person["y_m"])
        zone = next((z for z in zones if z.get("id") == zid), None)
        person["zone_id"] = zid
        person["zone_measured"] = bool(zone.get("measured", True)) if zone else None
    return {"at_s": float(at_s), "people": people, "count": len(people)}


def indoor_zone_counts_at(payload: dict, at_s: float) -> dict:
    """Per-zone headcount at an instant; unmeasured zones stay null."""
    tracks = group_track_points(payload.get("detections") or [])
    people = people_at(tracks, at_s)
    zones_out = []
    for zone in payload.get("zones") or []:
        zid = zone.get("id")
        if not zone.get("measured", True):
            zones_out.append(
                {
                    "zone_id": zid,
                    "name": zone.get("name"),
                    "count": None,
                    "status": "not_measured",
                    "display": "Not measured",
                }
            )
            continue
        count = sum(
            1
            for p in people
            if zone_for_point([zone], p["x_m"], p["y_m"]) == zid
        )
        zones_out.append(
            {
                "zone_id": zid,
                "name": zone.get("name"),
                "count": count,
                "status": "measured",
                "display": str(count),
            }
        )
    return {"at_s": float(at_s), "zones": zones_out}


def indoor_ops_report(
    payload: dict,
    *,
    window_start_s: float = 0.0,
    window_minutes: float = 15.0,
    bucket_s: float = 60.0,
) -> dict:
    site = payload.get("site") or {}
    return build_ops_report(
        payload.get("zones") or [],
        payload.get("cameras") or [],
        payload.get("detections") or [],
        window_start_s=window_start_s,
        window_minutes=window_minutes,
        bucket_s=bucket_s,
        site_id=site.get("id") or (payload.get("floor") or {}).get("id"),
        generated_at_s=time.time(),
    )
