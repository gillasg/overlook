"""Thin read-only view models for the web UI (overview, camera status, timeline, BYO cameras).

Nothing here fetches a feed or invents data: status comes from the live overlay frame age
and the verified config flags, timelines come from processed tracks, and user-added RTSP
cameras stay ``pending`` until the local pipeline is pointed at them.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

LIVE_FRESH_S = 30.0
CATALOG_PATH = Path(__file__).resolve().parents[1] / "data" / "camera_catalog.jsonl"

STATUS_LABELS = {
    "live": "Live now",
    "degraded": "Verified feed — no fresh frame held right now",
    "archive": "Archive sample only",
    "offline": "Offline",
}


def camera_status(public: dict) -> str:
    """Honest per-camera status from the public camera record.

    ``live`` here means the server currently holds a fresh frame: the live
    overlay (30 s window unless the camera carries its own snapshot window)
    or a snapshot fetched within that camera's operator cadence window.
    Snapshot-only catalogue cameras whose metadata is freshly refreshed are
    also live: their frame is fetched on demand as soon as one is opened.
    """
    if public.get("online") is False:
        return "offline"
    if public.get("live"):
        age = public.get("last_frame_age_s")
        window = float(public.get("live_fresh_window_s") or LIVE_FRESH_S)
        if age is None or float(age) <= window:
            return "live"
        return "degraded"
    if public.get("snapshot_only") and public.get("snapshot_feed_live"):
        return "live"
    if public.get("feed_verified_live"):
        return "degraded"
    if public.get("frame_available"):
        return "archive"
    return "offline"


def with_status(public: dict) -> dict:
    status = camera_status(public)
    return {**public, "status": status, "status_label": STATUS_LABELS[status]}


@lru_cache(maxsize=4)
def _count_catalog_rows(path: str, _mtime_ns: int, _size: int) -> int:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return 0


def catalog_total() -> int:
    """Camera rows in the merged verified catalogue (zero when it is absent).

    The running service loads the live overlay + keyless sources; the merged
    catalogue is the count the top-bar pill and search placeholder advertise.
    """
    try:
        stat = CATALOG_PATH.stat()
    except OSError:
        return 0
    return _count_catalog_rows(str(CATALOG_PATH), stat.st_mtime_ns, stat.st_size)


DUPLICATE_REASONS = {"duplicate_id", "duplicate_url", "duplicate_location"}


def catalog_served(state) -> int:
    """Rows from the merged catalogue the running registry actually represents.

    A validated row counts as served whether it loaded as its own camera or
    deduped onto an already-served config/global camera. Invalid rows are the
    only ones that are not served.
    """
    stats = getattr(state, "catalog_stats", None) or {}
    if not stats.get("enabled"):
        return 0
    reasons = stats.get("reasons") or {}
    invalid = sum(n for reason, n in reasons.items() if reason not in DUPLICATE_REASONS)
    return max(0, int(stats.get("rows") or 0) - invalid)


def overview(state) -> dict:
    """Level-1 globe payload: one entry per cluster with honest status counts."""
    snap = state.snapshot(None)
    live_by_cluster: dict[str, dict[str, int]] = {}
    for t in snap["tracks"]:
        if t.get("source") != "live" or not t.get("active"):
            continue
        row = live_by_cluster.setdefault(t["cluster"], {"live_detections": 0, "live_persons": 0, "live_vehicles": 0})
        row["live_detections"] += 1
        if t["class_name"] == "person":
            row["live_persons"] += 1
        else:
            row["live_vehicles"] += 1
    anomalies = state.anomalies_snapshot(None)
    anomaly_by_cluster: dict[str, int] = {}
    for a in anomalies.get("anomalies", []):
        cam = state.cameras.get(a.get("camera_id"), {})
        if cam:
            anomaly_by_cluster[cam["cluster"]] = anomaly_by_cluster.get(cam["cluster"], 0) + 1

    clusters = []
    totals = {"live": 0, "degraded": 0, "archive": 0, "offline": 0}
    # One pass over the cameras (the old nested scan re-ran camera_public for
    # every cluster x camera pair; at 11.5k cameras that cost ~1 s per call).
    # At ~19.6k cameras the batched light-status tally keeps this ~50 ms.
    counts_by_cluster = state.status_counts_by_cluster()
    for meta in state.clusters_public():
        counts = counts_by_cluster.get(
            meta["id"], {"live": 0, "degraded": 0, "archive": 0, "offline": 0}
        )
        for key, value in counts.items():
            totals[key] += value
        live_row = live_by_cluster.get(meta["id"], {"live_detections": 0, "live_persons": 0, "live_vehicles": 0})
        clusters.append(
            {
                "id": meta["id"],
                "name": meta.get("name"),
                "city": meta.get("city"),
                "country": meta.get("country"),
                "center": meta.get("center"),
                "camera_count": sum(counts.values()),
                "status_counts": counts,
                "track_count": meta.get("track_count", 0),
                "anomalies": anomaly_by_cluster.get(meta["id"], 0),
                **live_row,
            }
        )
    return {
        "generated_at": time.time(),
        "live_overlay": bool(state.live.health().get("enabled")),
        "anomaly_engine": bool(anomalies.get("enabled")),
        "catalog_total": catalog_total(),
        "catalog_served": catalog_served(state),
        "catalog": state.catalog_stats,
        "camera_total": sum(totals.values()),
        "status_counts": totals,
        "status_labels": STATUS_LABELS,
        "clusters": clusters,
        "byo_cameras": len(byo.list()),
    }


def camera_timeline(state, camera_id: str, limit: int = 120) -> dict | None:
    """Retroactive sightings for one camera, newest first, from processed tracks only."""
    cam = state.cameras.get(camera_id)
    if not cam:
        return None
    rows = [t for t in state.tracks if t["camera_id"] == camera_id]
    rows.sort(key=lambda t: float(t.get("started_at") or 0), reverse=True)
    items = [
        {
            "track_id": t["id"],
            "entity_id": t.get("entity_id"),
            "class_name": t["class_name"],
            "confidence": t.get("confidence"),
            "started_at": t.get("started_at"),
            "duration": t.get("duration"),
            "crop": t.get("crop"),
            "source": "live" if t.get("source") == "live" else "archive",
        }
        for t in rows[:limit]
    ]
    times = [float(i["started_at"]) for i in items if i["started_at"]]
    return {
        "camera_id": camera_id,
        "count": len(rows),
        "start": min(times) if times else None,
        "end": max(times) if times else None,
        "items": items,
        "source": "archive" if all(i["source"] == "archive" for i in items) else "mixed",
    }


_RTSP_RE = re.compile(r"^rtsps?://[^\s/]+(/[^\s]*)?$", re.IGNORECASE)


def redact_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    if parts.username or parts.password:
        host = f"***@{host}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, ""))


class ByoRegistry:
    """In-memory, process-local list of user-supplied RTSP cameras.

    The server never connects to these URLs. Each entry stays ``pending`` and is never
    reported as live; the local pipeline owns ingest.
    """

    def __init__(self, cap: int = 32) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}
        self.cap = cap

    def add(self, *, name: str, url: str, lat: float, lon: float, heading_deg: float = 0.0) -> dict:
        url = url.strip()
        if not _RTSP_RE.match(url):
            raise ValueError("url must be rtsp:// or rtsps://")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("lat/lon out of range")
        with self._lock:
            if len(self._items) >= self.cap:
                raise ValueError(f"at most {self.cap} BYO cameras")
            cam_id = f"byo-{uuid.uuid4().hex[:8]}"
            item = {
                "id": cam_id,
                "name": name.strip()[:80] or "My camera",
                "url": redact_url(url),
                "lat": lat,
                "lon": lon,
                "heading_deg": heading_deg % 360,
                "status": "pending",
                "status_label": "Added locally, not ingested yet",
                "feed_verified_live": False,
                "created_at": time.time(),
            }
            self._items[cam_id] = item
            return dict(item)

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(v) for v in self._items.values()]

    def delete(self, cam_id: str) -> bool:
        with self._lock:
            return self._items.pop(cam_id, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


byo = ByoRegistry()
