"""Load the merged verified camera catalogue (``data/camera_catalog.jsonl``).

The regional harvest writes one verified row per public camera. This module is the
runtime bridge that turns those rows into the same camera records the config clusters
and the keyless global catalogue already use, so ``/api/cameras`` can serve every row
instead of only counting it.

Rules:

* Only rows whose ``source.verified_live`` is true are admitted (project rule 1).
* A row must carry a media URL (``image_url`` / ``static_url`` / ``stream_url``).
* Rows without coordinates stay searchable but are marked ``has_coordinates: false``
  and are never plotted on the map. Nothing is silently dropped except invalid rows,
  and every skip is counted with a reason.
* Dedupe mirrors ``tools/harvest_official_cameras.py``: camera id, media URL and a
  rounded ``(lat, lon, normalised name)`` location key, checked against the cameras
  already loaded from ``config/`` and the keyless global catalogue.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from ingest.sources import ROOT

CATALOG_PATH = ROOT / "data" / "camera_catalog.jsonl"

REQUIRED_KEYS = {
    "id",
    "name",
    "operator",
    "cluster",
    "source",
    "lat",
    "lon",
    "heading_deg",
    "heading_known",
    "fov_deg",
    "camera_fov_polygon",
    "tier",
    "dynamic",
}

# Display metadata for the regional clusters produced by the harvest shards.
# Unknown slugs fall back to a humanised slug and a centroid derived from the rows.
CLUSTER_INFO: dict[str, tuple[str, str, str]] = {
    "florida": ("Florida 511 Traffic Cameras", "Florida", "US"),
    "taiwan_highway_bureau": ("Taiwan Highway Bureau Cameras", "Taiwan", "TW"),
    "spain_dgt": ("Spain DGT Traffic Cameras", "Spain", "ES"),
    "new_york_511": ("New York 511 Cameras", "New York", "US"),
    "minnesota": ("Minnesota 511 Cameras", "Minnesota", "US"),
    "taiwan_freeway": ("Taiwan Freeway Bureau Cameras", "Taiwan", "TW"),
    "british_columbia": ("DriveBC Cameras", "British Columbia", "CA"),
    "hong_kong": ("Hong Kong Traffic Cameras", "Hong Kong", "HK"),
    "colorado": ("Colorado COtrip Cameras", "Colorado", "US"),
    "nyc_dot": ("NYC DOT Cameras", "New York", "US"),
    "norway_vegvesen": ("Norway Statens vegvesen Cameras", "Norway", "NO"),
    "caltrans_d10": ("Caltrans District 10 Cameras", "Stockton", "US"),
    "caltrans_d11": ("Caltrans District 11 Cameras", "San Diego", "US"),
    "caltrans_d12": ("Caltrans District 12 Cameras", "Santa Ana", "US"),
    "queensland": ("Queensland Traffic Cameras", "Queensland", "AU"),
    "netherlands_rws": ("Rijkswaterstaat Cameras", "Netherlands", "NL"),
    "france_lyon": ("Lyon Metropole Cameras", "Lyon", "FR"),
    "singapore_lta": ("Singapore LTA Cameras", "Singapore", "SG"),
    "finland_helsinki": ("Helsinki Road Cameras", "Helsinki", "FI"),
    "finland_tampere": ("Tampere Road Cameras", "Tampere", "FI"),
    "finland_turku": ("Turku Road Cameras", "Turku", "FI"),
    "finland_oulu": ("Oulu Road Cameras", "Oulu", "FI"),
    "sydney": ("Sydney / NSW Live Traffic", "Sydney", "AU"),
}


def media_url_of(camera: dict) -> str:
    source = camera.get("source") or {}
    return str(
        source.get("image_url") or source.get("static_url") or source.get("stream_url") or ""
    )


def location_key(camera: dict) -> tuple[float, float, str] | None:
    try:
        lat, lon = float(camera["lat"]), float(camera["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    name = re.sub(r"[^a-z0-9]+", " ", str(camera.get("name") or "").lower()).strip()
    return (round(lat, 5), round(lon, 5), name)


def _coordinates(row: dict) -> tuple[float | None, float | None, bool]:
    """Return ``(lat, lon, has_coordinates)``; ``None`` means deliberately absent."""
    raw_lat, raw_lon = row.get("lat"), row.get("lon")
    if raw_lat is None and raw_lon is None:
        return None, None, False
    try:
        lat, lon = float(raw_lat), float(raw_lon)
    except (TypeError, ValueError):
        raise ValueError("invalid_coordinates") from None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError("invalid_coordinates")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("invalid_coordinates")
    return lat, lon, True


def _cluster_meta(cluster_id: str, cameras: list[dict]) -> dict:
    name, city, country = CLUSTER_INFO.get(
        cluster_id,
        (cluster_id.replace("_", " ").title(), cluster_id.replace("_", " ").title(), ""),
    )
    points = [
        (float(cam["lat"]), float(cam["lon"]))
        for cam in cameras
        if cam.get("lat") is not None and cam.get("lon") is not None
    ]
    if points:
        center = {
            "lat": round(sum(p[0] for p in points) / len(points), 6),
            "lon": round(sum(p[1] for p in points) / len(points), 6),
        }
    else:
        center = {"lat": 0.0, "lon": 0.0}
    return {
        "id": cluster_id,
        "name": name,
        "city": city,
        "country": country,
        "center": center,
        "corridor_m": 0,
        "camera_count": len(cameras),
        "hd_camera_count": 0,
        "tiers": ["snapshot"],
        "description": (
            "Verified public cameras from the merged regional catalogue. Snapshot images "
            "are fetched on demand at the operator's cadence."
        ),
        "source": "camera_catalog",
    }


def _normalise(row: dict, cluster_meta: dict, has_coordinates: bool) -> dict:
    lat, lon = row.get("lat"), row.get("lon")
    source = dict(row.get("source") or {})
    tier = row.get("tier") or "snapshot"
    return {
        "id": row["id"],
        "name": str(row["name"]).strip(),
        "operator": row.get("operator") or "Public feed",
        "cluster": row["cluster"],
        "cluster_name": cluster_meta["name"],
        "city": cluster_meta["city"],
        "source": source,
        "lat": lat,
        "lon": lon,
        "has_coordinates": has_coordinates,
        "heading_deg": row.get("heading_deg") or 0,
        "heading_known": bool(row.get("heading_known")),
        "fov_deg": row.get("fov_deg") or 52.0,
        "camera_fov_polygon": row.get("camera_fov_polygon") or [],
        "tier": tier,
        "dynamic": bool(row.get("dynamic", True)),
        "online": True,
        "fps": source.get("fps") or 0.2,
        "resolution": None,
        "frame_available": False,
        "last_sample_at": None,
        "last_snapshot_at": None,
        "catalog": True,
        "catalog_origin": "camera_catalog.jsonl",
    }


def load_camera_catalog(
    path: str | Path,
    existing_cameras: dict[str, dict],
) -> dict:
    """Read, validate, dedupe and normalise catalogue rows.

    ``existing_cameras`` is the already-loaded registry (config clusters + keyless
    global catalogue). It is only read, never mutated. The return value is::

        {"cameras": [...], "clusters": [...], "report": {...}}

    where ``report`` carries the full loaded/skipped-with-reason tally.
    """
    path = Path(path)
    report: dict = {
        "path": str(path),
        "rows": 0,
        "loaded": 0,
        "skipped": 0,
        "reasons": {},
        "with_coordinates": 0,
        "without_coordinates": 0,
        "clusters": 0,
        "duplicate_ids": 0,
        "matched_existing": 0,
        "error": None,
    }
    skipped_examples: list[dict] = []

    def skip(row_id: str, reason: str) -> None:
        report["skipped"] += 1
        report["reasons"][reason] = report["reasons"].get(reason, 0) + 1
        if len(skipped_examples) < 12:
            skipped_examples.append({"id": row_id, "reason": reason})

    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    seen_locs: set[tuple] = set()
    for cam in existing_cameras.values():
        cid = str(cam.get("id") or "")
        if cid:
            seen_ids.add(cid)
        url = media_url_of(cam)
        if url:
            seen_urls.add(url)
        loc = location_key(cam)
        if loc:
            seen_locs.add(loc)

    accepted: list[dict] = []

    try:
        handle = path.open("r", encoding="utf-8")
    except OSError as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["skipped_examples"] = skipped_examples
        return {"cameras": [], "clusters": [], "report": report}

    with handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            report["rows"] += 1
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                skip(f"line:{line_no}", "bad_json")
                continue
            if not isinstance(row, dict):
                skip(f"line:{line_no}", "invalid_row")
                continue

            row_id = str(row.get("id") or "")
            if not row_id:
                skip(f"line:{line_no}", "missing_id")
                continue
            missing = REQUIRED_KEYS - set(row.keys())
            if missing:
                skip(row_id, "missing_keys")
                continue
            if not str(row.get("name") or "").strip():
                skip(row_id, "missing_name")
                continue
            cluster_id = str(row.get("cluster") or "").strip()
            if not cluster_id:
                skip(row_id, "missing_cluster")
                continue

            source = row.get("source")
            if not isinstance(source, dict) or not media_url_of(row):
                skip(row_id, "no_media_url")
                continue
            if source.get("verified_live") is not True:
                skip(row_id, "unverified_source")
                continue

            try:
                lat, lon, has_coordinates = _coordinates(row)
            except ValueError as exc:
                skip(row_id, str(exc))
                continue

            if row_id in seen_ids:
                if row_id in existing_cameras:
                    report["matched_existing"] += 1
                skip(row_id, "duplicate_id")
                continue
            url = media_url_of(row)
            if url and url in seen_urls:
                skip(row_id, "duplicate_url")
                continue
            if has_coordinates:
                row = {**row, "lat": lat, "lon": lon}
                loc = location_key(row)
                if loc and loc in seen_locs:
                    skip(row_id, "duplicate_location")
                    continue
                seen_locs.add(loc)
            else:
                row = {**row, "lat": None, "lon": None}
                loc = None

            seen_ids.add(row_id)
            if url:
                seen_urls.add(url)
            accepted.append(row)

    cameras: list[dict] = []
    cluster_stats: dict[str, dict] = {}
    by_cluster: dict[str, list[dict]] = {}
    for row in accepted:
        by_cluster.setdefault(row["cluster"], []).append(row)

    meta_by_cluster = {
        cid: _cluster_meta(cid, rows) for cid, rows in by_cluster.items()
    }
    for row in accepted:
        meta = meta_by_cluster[row["cluster"]]
        has_coordinates = row.get("lat") is not None and row.get("lon") is not None
        cam = _normalise(row, meta, has_coordinates)
        cameras.append(cam)
        cluster_stats[row["cluster"]] = cluster_stats.get(row["cluster"], 0) + 1

    for cid, meta in meta_by_cluster.items():
        meta["camera_count"] = cluster_stats.get(cid, 0)

    report["loaded"] = len(cameras)
    report["with_coordinates"] = sum(1 for cam in cameras if cam["has_coordinates"])
    report["without_coordinates"] = report["loaded"] - report["with_coordinates"]
    report["clusters"] = len(meta_by_cluster)
    report["duplicate_ids"] = report["reasons"].get("duplicate_id", 0)
    report["skipped_examples"] = skipped_examples
    return {
        "cameras": cameras,
        "clusters": sorted(meta_by_cluster.values(), key=lambda m: m["id"]),
        "report": report,
    }
