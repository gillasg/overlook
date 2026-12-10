"""In-memory radar state: cameras, replay tracks, cross-camera entities and search."""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time

from envutil import env, env_flag
from ingest.global_cameras import (
    SNAPSHOT_FRESH_WINDOW_S,
    SNAPSHOT_MIN_INTERVAL_S,
    fetch_catalog,
    fetch_snapshot,
    load_catalog_cache,
    save_catalog_cache,
    snapshot_url,
    source_link_for,
)
from ingest.sources import ROOT, STATUS_PATH, TRACKS_PATH, load_config
from pipeline.reid_graph import build_trajectories, link_live_tracks

from . import frames
from .anomaly import AnomalyMonitor
from .camera_catalog import CATALOG_PATH as CAMERA_CATALOG_PATH, load_camera_catalog
from .live import LiveDotTracker
from .search import filter_results, live_class_matches, parse_nl_query, search_highlights, source_counts
from .views import with_status

SEARCH_INDEX_PATH = ROOT / "data" / "tracks" / "search_index.json"
LIVE_STATUS_WINDOW_S = 30.0
EARTH_R = 6371008.8


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def _has_coordinates(cam: dict) -> bool:
    return isinstance(cam.get("lat"), (int, float)) and isinstance(cam.get("lon"), (int, float))


def _stable_phase(key: str, modulo: float) -> float:
    h = int(hashlib.sha256(key.encode()).hexdigest()[:12], 16)
    return (h % 10_000) / 10_000.0 * modulo


def _interp(observations: list[dict], t: float) -> dict:
    if not observations:
        return {"lat": 0.0, "lon": 0.0, "t": 0.0}
    if t <= observations[0]["t"]:
        return observations[0]
    if t >= observations[-1]["t"]:
        return observations[-1]
    lo, hi = 0, len(observations) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if observations[mid]["t"] <= t:
            lo = mid
        else:
            hi = mid
    a, b = observations[lo], observations[hi]
    span = max(1e-6, b["t"] - a["t"])
    f = (t - a["t"]) / span
    return {
        "t": round(t, 3),
        "lat": a["lat"] + (b["lat"] - a["lat"]) * f,
        "lon": a["lon"] + (b["lon"] - a["lon"]) * f,
        "px": a.get("px"),
    }


class RadarState:
    def __init__(self):
        self.config: dict = {}
        self.replay: dict = {}
        self.tracks: list[dict] = []
        self.entities: dict[str, dict] = {}
        self.trajectories: list[dict] = []
        self.cameras: dict[str, dict] = {}
        self.status: dict = {}
        self.cluster_meta: dict[str, dict] = {}
        self.epoch = time.time()
        self.loaded_at = time.time()
        self._search = None
        self._search_lock = threading.Lock()
        self._search_error: str | None = None
        self._trends: dict[str, list[int]] = {}
        self.live = LiveDotTracker()
        self.anomalies = AnomalyMonitor()
        self._global_ids: set[str] = set()
        self.catalog_fetched_at: float | None = None
        self.catalog_error: str | None = None
        self.catalog_ids: set[str] = set()
        self.catalog_stats: dict = {}
        self.catalog_loaded_at: float | None = None
        self._catalog_lock = threading.Lock()
        self._catalog_stop = threading.Event()
        self._catalog_thread: threading.Thread | None = None
        self._snap_cache: dict[str, dict] = {}
        self._snap_failures: dict[str, float] = {}
        self._snap_lock = threading.Lock()

    # ------------------------------------------------------------------ loading
    def load(self) -> None:
        self.config = load_config()
        self.cameras = {}
        for name, cluster in self.config["clusters"].items():
            for cam in cluster["cameras"]:
                source = cam.get("source", {})
                self.cameras[cam["id"]] = {
                    **cam,
                    "cluster": name,
                    "cluster_name": cluster["name"],
                    "city": cluster["city"],
                    "online": True,
                    "tier": cam.get("tier", "identity_hd"),
                    "fps": source.get("fps") or (1 if source.get("kind") == "nyc_dot_jpeg" else 30),
                    "resolution": (
                        f"{cam['pose']['image_w']}x{cam['pose']['image_h']}"
                        if cam.get("pose")
                        else None
                    ),
                }
        self.cluster_meta = {
            name: {
                "id": name,
                "name": c["name"],
                "city": c["city"],
                "country": c["country"],
                "center": c["center"],
                "corridor_m": c["corridor_m"],
                "camera_count": c["camera_count"],
                "hd_camera_count": c["hd_camera_count"],
                "tiers": c["tiers"],
                "description": c["description"],
            }
            for name, c in self.config["clusters"].items()
        }

        if TRACKS_PATH.exists():
            try:
                self.replay = json.loads(TRACKS_PATH.read_text())
            except json.JSONDecodeError:
                self.replay = {}
        self.tracks = self.replay.get("tracks", [])
        for ent in self.replay.get("entities", []):
            self.entities[ent["entity_id"]] = ent
        for tr in self.tracks:
            tr.setdefault("entity_id", tr["id"])
            if tr["entity_id"] in self.entities:
                self.entities[tr["entity_id"]].setdefault("track_ids", [])
                if tr["id"] not in self.entities[tr["entity_id"]]["track_ids"]:
                    self.entities[tr["entity_id"]]["track_ids"].append(tr["id"])

        self.trajectories = list(self.replay.get("trajectories") or [])
        if not self.trajectories and self.tracks:
            camera_names = {cid: cam["name"] for cid, cam in self.cameras.items()}
            self.trajectories = build_trajectories(self.tracks, camera_names=camera_names)
        if not self.entities:
            for trajectory in self.trajectories:
                self.entities[trajectory["entity_id"]] = trajectory

        if STATUS_PATH.exists():
            try:
                self.status = json.loads(STATUS_PATH.read_text()).get("cameras", {})
            except json.JSONDecodeError:
                self.status = {}
        for cid, cam in self.cameras.items():
            st = self.status.get(cid, {})
            cam["online"] = st.get("state", "online") in ("online", "degraded")
            cam["last_frame_age_s"] = st.get("last_frame_age_s")
            cam["frames_seen"] = st.get("frames_seen", 0)
            cam["latency_ms"] = st.get("latency_ms")
            cam["status_error"] = st.get("last_error")

        for cam in self.cameras.values():
            sample_files = frames.camera_sample_frames(cam["id"])
            cam["frame_available"] = bool(
                sample_files or frames.camera_crop_frames(cam["id"], self.tracks)
            )
            cam["last_sample_at"] = (
                max((p.stat().st_mtime for p in sample_files), default=None) if sample_files else None
            )
            cam.setdefault("last_snapshot_at", None)

        if self._global_catalog_enabled():
            cached = load_catalog_cache()
            if cached:
                try:
                    self._apply_catalog(cached)
                except Exception as exc:  # noqa: BLE001
                    self.catalog_error = str(exc)[:300]

        if self._camera_catalog_enabled():
            self._apply_file_catalog()

        self._trends = self._build_trends()
        self.epoch = time.time()
        self.loaded_at = time.time()

    def _build_trends(self, buckets: int = 12) -> dict[str, list[int]]:
        """Compact per-camera crowd sparkline from the replay observation timeline."""
        trends: dict[str, list[int]] = {}
        by_cam: dict[str, list[dict]] = {}
        for tr in self.tracks:
            by_cam.setdefault(tr["camera_id"], []).append(tr)
        for cam_id, tracks in by_cam.items():
            longest = max((float(t.get("duration") or 0.0) for t in tracks), default=1.0) or 1.0
            bins = [set() for _ in range(buckets)]
            for tr in tracks:
                for obs in tr.get("observations", []):
                    idx = min(buckets - 1, max(0, int(float(obs.get("t") or 0.0) / longest * buckets)))
                    bins[idx].add(tr["id"])
            trends[cam_id] = [len(b) for b in bins]
        return trends

    # ---------------------------------------------------------- global catalog
    def _global_catalog_enabled(self) -> bool:
        """Global snapshot catalogue on by default; off under OVERLOOK_LIVE=0.

        Tests set OVERLOOK_LIVE=0, which keeps pytest fully offline. Production
        (the systemd unit) sets neither variable, so the globe lights up.
        OVERLOOK_GLOBAL_CATALOG explicitly wins when set.
        """
        raw = env("GLOBAL_CATALOG")
        if raw is not None:
            return raw.strip().lower() not in ("0", "false", "off", "no", "")
        return env_flag("LIVE", default=True)

    def _snapshot_fetch_enabled(self) -> bool:
        raw = env("SNAPSHOT_FETCH")
        if raw is not None:
            return raw.strip().lower() not in ("0", "false", "off", "no", "")
        return env_flag("LIVE", default=True)

    def _apply_catalog(self, payload: dict) -> None:
        with self._catalog_lock:
            for cid in list(self._global_ids):
                self.cameras.pop(cid, None)
            for meta in payload.get("clusters") or []:
                self.cluster_meta.pop(meta["id"], None)
            new_ids: set[str] = set()
            for cam in payload.get("cameras") or []:
                cid = cam["id"]
                if cid in self.cameras:
                    continue
                cam.setdefault("last_snapshot_at", None)
                cam.setdefault("last_sample_at", None)
                self.cameras[cid] = cam
                new_ids.add(cid)
            self._global_ids = new_ids
            for meta in payload.get("clusters") or []:
                self.cluster_meta[meta["id"]] = meta
            counts: dict[str, int] = {}
            for cam in self.cameras.values():
                counts[cam["cluster"]] = counts.get(cam["cluster"], 0) + 1
            for meta in self.cluster_meta.values():
                meta["camera_count"] = counts.get(meta["id"], meta.get("camera_count", 0))
            self.catalog_fetched_at = payload.get("fetched_at")
            self.catalog_error = None

    def _camera_catalog_enabled(self) -> bool:
        """Merged regional catalogue on by default; off under OVERLOOK_LIVE=0.

        ``OVERLOOK_CAMERA_CATALOG`` wins when set. Pytest sets OVERLOOK_LIVE=0
        so the suite keeps the small config-only registry and stays fast.
        """
        raw = env("CAMERA_CATALOG")
        if raw is not None:
            return raw.strip().lower() not in ("0", "false", "off", "no", "")
        return env_flag("LIVE", default=True)

    def _apply_file_catalog(self) -> None:
        """Merge ``data/camera_catalog.jsonl`` into the live camera registry once."""
        started = time.time()
        try:
            result = load_camera_catalog(CAMERA_CATALOG_PATH, self.cameras)
        except Exception as exc:  # noqa: BLE001 - never take the service down for this
            self.catalog_stats = {
                "path": str(CAMERA_CATALOG_PATH),
                "enabled": True,
                "error": f"{type(exc).__name__}: {exc}"[:300],
            }
            self.catalog_loaded_at = time.time()
            return
        new_ids: set[str] = set()
        for cam in result.get("cameras") or []:
            cid = cam["id"]
            if cid in self.cameras:
                continue
            self.cameras[cid] = cam
            new_ids.add(cid)
        self.catalog_ids = new_ids
        for meta in result.get("clusters") or []:
            self.cluster_meta.setdefault(meta["id"], meta)
        report = dict(result.get("report") or {})
        report["enabled"] = True
        report["elapsed_ms"] = round((time.time() - started) * 1000, 1)
        report["served"] = len(new_ids)
        self.catalog_stats = report
        self.catalog_loaded_at = time.time()

    def _catalog_refresh_loop(self) -> None:
        while not self._catalog_stop.is_set():
            try:
                payload = fetch_catalog()
                if payload.get("cameras"):
                    self._apply_catalog(payload)
                    try:
                        save_catalog_cache(payload)
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as exc:  # noqa: BLE001
                self.catalog_error = str(exc)[:300]
            self._catalog_stop.wait(3600)

    def start_global_catalog(self) -> None:
        if not self._global_catalog_enabled() or self._catalog_thread is not None:
            return
        self._catalog_thread = threading.Thread(
            target=self._catalog_refresh_loop, daemon=True, name="global-catalog"
        )
        self._catalog_thread.start()

    def stop_global_catalog(self) -> None:
        self._catalog_stop.set()

    def catalog_health(self) -> dict:
        fresh = bool(
            self.catalog_fetched_at
            and time.time() - float(self.catalog_fetched_at) <= 7200
        )
        return {
            "enabled": self._global_catalog_enabled(),
            "cameras": len(self._global_ids),
            "fetched_at": self.catalog_fetched_at,
            "fresh": fresh,
            "error": self.catalog_error,
            "file_catalog": self.catalog_stats or {
                "enabled": self._camera_catalog_enabled(),
                "path": str(CAMERA_CATALOG_PATH),
                "served": len(self.catalog_ids),
            },
        }

    def start_live(self) -> None:
        self.start_global_catalog()
        if not env_flag("LIVE", default=True):
            return
        self.live.start()
        if self.live.enabled:
            self.anomalies.start(self.live, self.cameras)

    def stop_live(self) -> None:
        self.stop_global_catalog()
        self.anomalies.stop()
        self.live.stop()

    # ------------------------------------------------------------------ replay
    def cluster_tracks(self, cluster: str | None) -> list[dict]:
        if cluster and cluster != "all":
            return [t for t in self.tracks if t["cluster"] == cluster]
        return list(self.tracks)

    def loop_seconds(self, cluster: str | None) -> float:
        tracks = self.cluster_tracks(cluster)
        return max(10.0, max((t["duration"] for t in tracks), default=4.0) + 5.0)

    def trajectories_for(self, cluster: str | None) -> list[dict]:
        if cluster in (None, "all"):
            return list(self.trajectories)
        return [t for t in self.trajectories if t.get("cluster") == cluster]

    def trajectories_public(self, cluster: str | None = None, source: str = "all") -> dict:
        items = self.trajectories_for(cluster)
        live = link_live_tracks(
            self.live.snapshot(cluster),
            camera_names={cid: cam["name"] for cid, cam in self.cameras.items()},
        )
        items = items + live
        if source in ("live", "archive"):
            items = [t for t in items if t.get("source") == source]
        return {
            "generated_at": time.time(),
            "cluster": cluster or "all",
            "source": source,
            "trajectories": items,
            "counts": {
                "live": sum(1 for t in items if t.get("source") == "live"),
                "archive": sum(1 for t in items if t.get("source") == "archive"),
                "total": len(items),
            },
        }

    def anomalies_snapshot(self, cluster: str | None = None) -> dict:
        return self.anomalies.snapshot(cluster)

    def snapshot(
        self, cluster: str | None = None, now: float | None = None, include_cameras: bool = False
    ) -> dict:
        now = now or time.time()
        tracks = self.cluster_tracks(cluster)
        loop = self.loop_seconds(cluster)
        out = []
        for tr in tracks:
            dur = max(0.0, float(tr["duration"]))
            phase = _stable_phase(tr["id"], loop)
            local = (now - self.epoch + phase) % loop
            active = local <= dur + 0.35
            pos = _interp(tr["observations"], min(local, dur)) if active else tr["observations"][-1]
            started_at = float(tr.get("started_at") or now)
            cam = self.cameras.get(tr["camera_id"], {})
            out.append(
                {
                    "id": tr["id"],
                    "entity_id": tr["entity_id"],
                    "camera_id": tr["camera_id"],
                    "camera_name": cam.get("name", tr["camera_id"]),
                    "cluster": tr["cluster"],
                    "class_name": tr["class_name"],
                    "confidence": tr["confidence"],
                    "lat": round(pos["lat"], 7),
                    "lon": round(pos["lon"], 7),
                    "t": round(min(local, dur), 2),
                    "duration": dur,
                    "active": active,
                    "crop": tr.get("crop"),
                    "bbox": tr.get("bbox"),
                    "frame_size": tr.get("frame_size"),
                    "started_at": started_at,
                    "timestamp": started_at,
                    "age_s": round(max(0.0, now - started_at), 1),
                    "source": "archive",
                    "is_live": False,
                    "label": "ARCHIVE",
                }
            )
        live = self.live.snapshot(cluster)
        out.extend(live)
        camera_names = {cid: cam["name"] for cid, cam in self.cameras.items()} if live else {}
        archive_trajectories = self.trajectories_for(cluster)
        live_trajectories = link_live_tracks(live, camera_names=camera_names)
        active = [t for t in out if t["active"]]
        active_archive = [t for t in active if t["source"] == "archive"]
        persons = sum(1 for t in active if t["class_name"] == "person")
        vehicles = len(active) - persons
        return {
            "server_time": now,
            "mode": "replay",
            "phase": 3,
            "cluster": cluster or "all",
            "loop_s": loop,
            "tracks": out,
            "links": self.cross_links(cluster, now=now, live_tracks=live),
            "trajectories": archive_trajectories + live_trajectories,
            "stats": {
                "active": len(active),
                "archive_active": len(active_archive),
                "persons": persons,
                "vehicles": vehicles,
                "total": len(out),
                "entities": len({t["entity_id"] for t in out}),
                "cross_camera_entities": len(self.trajectories),
                "trajectories": len(archive_trajectories) + len(live_trajectories),
                "live_trajectories": len(live_trajectories),
                "live": len(live),
            },
            "cameras": (
                [
                    self.camera_public(c)
                    for c in self.cameras.values()
                    if cluster in (None, "all") or c["cluster"] == cluster
                ]
                if include_cameras
                else []
            ),
        }

    # ------------------------------------------------------------------ cameras
    def _snapshot_entry(self, camera_id: str) -> dict | None:
        with self._snap_lock:
            entry = self._snap_cache.get(camera_id)
            return dict(entry) if entry else None

    def camera_public(self, cam: dict) -> dict:
        now = time.time()
        overlay_live = self.live.has_frame(cam["id"])
        frame = self.live.latest_frame(cam["id"]) if overlay_live else None
        source = cam.get("source") or {}
        kind = source.get("kind")
        snap_entry = self._snapshot_entry(cam["id"])
        snap_fresh_window = SNAPSHOT_FRESH_WINDOW_S.get(kind or "")
        snap_age = (
            round(max(0.0, now - float(snap_entry["fetched_at"])), 1)
            if snap_entry and snap_fresh_window
            else None
        )
        snap_live = bool(
            snap_entry
            and snap_age is not None
            and snap_age <= snap_fresh_window
            and self._snapshot_fetch_enabled()
        )
        live = bool(overlay_live or snap_live)
        catalog_fresh = bool(
            self.catalog_fetched_at and now - float(self.catalog_fetched_at) <= 7200
        )
        snapshot_only = bool(
            source.get("snapshot_only")
            or cam.get("id") in self._global_ids
            or cam.get("catalog")
            or kind == "nyc_dot_jpeg"
        )
        snapshot_feed_live = bool(
            snapshot_only
            and source.get("verified_live")
            and self._snapshot_fetch_enabled()
            and (
                catalog_fresh
                or kind == "nyc_dot_jpeg"
                or cam.get("id") in self._global_ids
                or cam.get("catalog")
            )
        )
        last_available_at = (
            cam.get("last_snapshot_at")
            or (snap_entry or {}).get("fetched_at")
            or cam.get("last_sample_at")
        )
        if frame and frame.get("fetched_at"):
            last_available_at = max(
                [t for t in (last_available_at, float(frame["fetched_at"])) if t] or [None]
            )
        last_frame_age_s = (
            round(max(0.0, now - float(frame["fetched_at"])), 1)
            if frame
            else (
                snap_age
                if snap_age is not None
                else (
                    round(max(0.0, now - float(last_available_at)), 1)
                    if last_available_at
                    else cam.get("last_frame_age_s")
                )
            )
        )
        label, url = source_link_for(source, cam)
        meta = self.cluster_meta.get(cam["cluster"], {})
        if overlay_live:
            provenance = "live overlay frame"
        elif snap_live:
            provenance = "live snapshot fetched on demand"
        elif snapshot_only and snapshot_feed_live:
            provenance = "live snapshot feed — frame fetched when opened"
        elif source.get("verified_live"):
            provenance = "verified live feed, archive sample in this build"
        else:
            provenance = "archive only"
        live_window = (
            snap_fresh_window if (snap_live and not overlay_live) else LIVE_STATUS_WINDOW_S
        )
        public = {
            "id": cam["id"],
            "name": cam["name"],
            "operator": cam["operator"],
            "cluster": cam["cluster"],
            "cluster_name": cam.get("cluster_name") or meta.get("name"),
            "city": cam.get("city") or meta.get("city"),
            "lat": cam["lat"],
            "lon": cam["lon"],
            "has_coordinates": _has_coordinates(cam),
            "heading_deg": cam["heading_deg"],
            "fov_deg": cam["fov_deg"],
            "fov_polygon": cam["camera_fov_polygon"],
            "source_kind": kind,
            "source_label": label,
            "source_url": url,
            "snapshot_only": snapshot_only,
            "snapshot_feed_live": snapshot_feed_live,
            "feed_verified_live": bool(source.get("verified_live")),
            "provenance": provenance,
            "tier": cam.get("tier"),
            "resolution": cam.get("resolution"),
            "fps": cam.get("fps"),
            "online": cam.get("online", True),
            "last_frame_age_s": last_frame_age_s,
            "last_available_at": last_available_at,
            "live_fresh_window_s": live_window,
            "latency_ms": (frame or (snap_entry or {})).get("latency_ms") or cam.get("latency_ms"),
            "frames_seen": cam.get("frames_seen", 0),
            "calibration": cam.get("calibration", {}),
            "homography_verified": (cam.get("homography") or {}).get("verified", False),
            "live": live,
            "live_overlay": overlay_live,
            "feed_state": "LIVE" if live else "ARCHIVE",
            "frame_available": bool(live or snap_entry or cam.get("frame_available")),
        }
        public = with_status(public)
        if public["status"] == "live" and not public["live"]:
            public["feed_state"] = "LIVE"
        return public

    def clusters_public(self) -> list[dict]:
        counts: dict[str, int] = {}
        for cam in self.cameras.values():
            counts[cam["cluster"]] = counts.get(cam["cluster"], 0) + 1
        out = []
        for name, meta in self.cluster_meta.items():
            stats = self.replay.get("clusters", {}).get(name, {})
            out.append(
                {
                    **meta,
                    "camera_count": counts.get(name, meta.get("camera_count", 0)),
                    "track_count": stats.get("track_count", len([t for t in self.tracks if t["cluster"] == name])),
                    "entity_count": stats.get(
                        "entity_count", len({t["entity_id"] for t in self.tracks if t["cluster"] == name})
                    ),
                }
            )
        return out

    def status_counts_by_cluster(self) -> dict[str, dict[str, int]]:
        """Per-cluster honest status tally without building a public dict per camera.

        Mirrors ``views.camera_status`` using one batched live-frame set and the
        snapshot cache. The overview endpoint uses this so /api/overview stays
        around tens of milliseconds at ~19.6k cameras.
        """
        now = time.time()
        live_ids = self.live.fresh_ids()
        fetch_enabled = self._snapshot_fetch_enabled()
        catalog_fresh = bool(
            self.catalog_fetched_at and now - float(self.catalog_fetched_at) <= 7200
        )
        with self._snap_lock:
            snapshots = dict(self._snap_cache)
        counts: dict[str, dict[str, int]] = {}
        for cam in self.cameras.values():
            if cam.get("catalog"):
                # Every admitted catalogue row is verified live and snapshot-backed,
                # so its status only depends on whether on-demand fetch is enabled.
                # Skip the per-camera branch walk for ~17.5k rows; that keeps this
                # tally near the 2.1k-camera baseline.
                status = "live" if fetch_enabled else "degraded"
            else:
                status = self._light_status(
                    cam, live_ids, snapshots, fetch_enabled, catalog_fresh, now
                )
            row = counts.setdefault(
                cam["cluster"], {"live": 0, "degraded": 0, "archive": 0, "offline": 0}
            )
            row[status] += 1
        return counts

    def _light_status(
        self,
        cam: dict,
        live_ids: set[str],
        snapshots: dict[str, dict],
        fetch_enabled: bool,
        catalog_fresh: bool,
        now: float,
    ) -> str:
        if cam.get("online") is False:
            return "offline"
        source = cam.get("source") or {}
        kind = source.get("kind")
        overlay_live = cam["id"] in live_ids
        entry = snapshots.get(cam["id"])
        window = SNAPSHOT_FRESH_WINDOW_S.get(kind or "")
        snap_age = (
            round(max(0.0, now - float(entry["fetched_at"])), 1)
            if entry and window
            else None
        )
        snap_live = bool(
            entry and snap_age is not None and snap_age <= window and fetch_enabled
        )
        if overlay_live:
            return "live"
        if snap_live:
            return "live" if float(snap_age) <= float(window) else "degraded"
        snapshot_only = bool(
            source.get("snapshot_only")
            or cam.get("id") in self._global_ids
            or cam.get("catalog")
            or kind == "nyc_dot_jpeg"
        )
        snapshot_feed_live = bool(
            snapshot_only
            and source.get("verified_live")
            and fetch_enabled
            and (
                catalog_fresh
                or kind == "nyc_dot_jpeg"
                or cam.get("id") in self._global_ids
                or cam.get("catalog")
            )
        )
        if snapshot_only and snapshot_feed_live:
            return "live"
        if source.get("verified_live"):
            return "degraded"
        if cam.get("frame_available"):
            return "archive"
        return "offline"

    def _snapshot_selection(self, cam: dict) -> frames.FrameSelection | None:
        """Fresh on-demand snapshot for a camera, from cache or one upstream fetch."""
        source = cam.get("source") or {}
        kind = source.get("kind") or ""
        if not snapshot_url(source):
            return None
        now = time.time()
        min_interval = SNAPSHOT_MIN_INTERVAL_S.get(kind, 30.0)
        with self._snap_lock:
            entry = self._snap_cache.get(cam["id"])
            failed_at = self._snap_failures.get(cam["id"], 0.0)
        if entry and now - float(entry["fetched_at"]) < min_interval:
            return self._entry_selection(cam["id"], entry)
        if not self._snapshot_fetch_enabled():
            return self._entry_selection(cam["id"], entry) if entry else None
        if now - failed_at < 30.0:
            return self._entry_selection(cam["id"], entry) if entry else None
        started = time.time()
        try:
            data = fetch_snapshot(source)
        except Exception:  # noqa: BLE001 - fall back to cache/sample, recorded honestly
            with self._snap_lock:
                self._snap_failures[cam["id"]] = time.time()
            return self._entry_selection(cam["id"], entry) if entry else None
        fetched_at = time.time()
        data = frames.ensure_jpeg(data)
        width, height = frames.jpeg_size(data)
        latency_ms = round((fetched_at - started) * 1000, 1)
        entry = {
            "jpeg": data,
            "fetched_at": fetched_at,
            "width": width,
            "height": height,
            "latency_ms": latency_ms,
        }
        with self._snap_lock:
            self._snap_cache[cam["id"]] = entry
            self._snap_failures.pop(cam["id"], None)
            while len(self._snap_cache) > 32:
                oldest = min(self._snap_cache, key=lambda k: self._snap_cache[k]["fetched_at"])
                del self._snap_cache[oldest]
        cam["last_snapshot_at"] = fetched_at
        cam["frames_seen"] = int(cam.get("frames_seen") or 0) + 1
        return self._entry_selection(cam["id"], entry)

    def _entry_selection(self, camera_id: str, entry: dict) -> frames.FrameSelection:
        return frames.FrameSelection(
            data=entry["jpeg"],
            source="snapshot",
            path=None,
            index=0,
            count=1,
            age_s=round(max(0.0, time.time() - float(entry["fetched_at"])), 1),
            width=int(entry.get("width") or 0),
            height=int(entry.get("height") or 0),
            fetched_at=float(entry["fetched_at"]),
        )

    def frame_for(self, camera_id: str, index: int | None = None) -> frames.FrameSelection | None:
        live = self.live.latest_frame(camera_id) if self.live.has_frame(camera_id) else None
        if live and index is None:
            return frames.select_frame(camera_id, self.tracks, live_frame=live, index=index)
        cam = self.cameras.get(camera_id)
        if cam and index is None:
            selection = self._snapshot_selection(cam)
            if selection:
                return selection
        return frames.select_frame(camera_id, self.tracks, live_frame=live, index=index)

    def frame_public(self, camera_id: str, index: int | None = None) -> dict | None:
        selection = self.frame_for(camera_id, index=index)
        if not selection:
            return None
        suffix = f"?index={selection.index}"
        cam = self.cameras.get(camera_id, {})
        return {
            "url": f"/api/cameras/{camera_id}/frame{suffix}",
            "source": selection.source,
            "badge": "LIVE" if selection.source in ("live", "snapshot") else "ARCHIVE",
            "fetched_at": selection.fetched_at,
            "last_available_at": selection.fetched_at or cam.get("last_snapshot_at") or cam.get("last_sample_at"),
            "index": selection.index,
            "count": selection.count,
            "age_s": selection.age_s,
            "width": selection.width,
            "height": selection.height,
        }

    def camera_telemetry(self, camera_id: str, now: float | None = None) -> dict | None:
        cam = self.cameras.get(camera_id)
        if not cam:
            return None
        now = now or time.time()
        public = self.camera_public(cam)
        snap = self.snapshot(cam["cluster"], now=now)
        tracks = [
            t
            for t in snap["tracks"]
            if t["camera_id"] == camera_id and (t["is_live"] or t["active"])
        ]
        detections = [
            {
                "track_id": t["id"],
                "class_name": t["class_name"],
                "confidence": t["confidence"],
                "bbox": t.get("bbox"),
                "frame_size": t.get("frame_size"),
                "source": t["source"],
                "label": t["label"],
                "age_s": t.get("age_s"),
            }
            for t in tracks
            if t.get("bbox")
        ]
        crowd_row = next(
            (row for row in self.crowd(cam["cluster"], now=now)["cameras"] if row["camera_id"] == camera_id),
            None,
        )
        links = [link for link in snap["links"] if camera_id in link.get("cameras", [])]
        selection = self.frame_for(camera_id)
        return {
            "camera": public,
            "badge": public["feed_state"],
            "frame": self.frame_public(camera_id),
            "telemetry": {
                "resolution": (
                    f"{selection.width}x{selection.height}"
                    if selection and selection.width
                    else public.get("resolution")
                ),
                "fps": public.get("fps"),
                "latency_ms": public.get("latency_ms"),
                "last_frame_age_s": public.get("last_frame_age_s"),
                "last_available_at": public.get("last_available_at"),
                "frame_source": selection.source if selection else None,
                "frame_index": selection.index if selection else None,
                "frame_count": selection.count if selection else 0,
                "online": public.get("online"),
            },
            "detections": detections,
            "crowd": crowd_row,
            "links": links,
        }

    # ------------------------------------------------------------------ crowd
    def crowd(self, cluster: str | None = None, now: float | None = None) -> dict:
        now = now or time.time()
        snap = self.snapshot(cluster, now=now)
        cams = [c for c in self.cameras.values() if cluster in (None, "all") or c["cluster"] == cluster]
        rows = []
        totals = {
            "live_persons": 0,
            "live_vehicles": 0,
            "history_persons": 0,
            "history_vehicles": 0,
        }
        for cam in cams:
            live_tracks = [t for t in snap["tracks"] if t["camera_id"] == cam["id"] and t["is_live"]]
            hist_tracks = [
                t for t in snap["tracks"] if t["camera_id"] == cam["id"] and not t["is_live"] and t["active"]
            ]
            live_persons = sum(1 for t in live_tracks if t["class_name"] == "person")
            hist_persons = sum(1 for t in hist_tracks if t["class_name"] == "person")
            live_total, hist_total = len(live_tracks), len(hist_tracks)
            trend = list(self._trends.get(cam["id"], [0] * 12))
            baseline = round(sum(trend) / len(trend), 2) if trend else 0.0
            delta = round(hist_total - baseline, 2)
            delta_pct = int(round((delta / baseline) * 100)) if baseline else (100 if hist_total else 0)
            public = self.camera_public(cam)
            rows.append(
                {
                    "camera_id": cam["id"],
                    "name": cam["name"],
                    "cluster": cam["cluster"],
                    "online": public["online"],
                    "feed_state": public["feed_state"],
                    "resolution": public.get("resolution"),
                    "fps": public.get("fps"),
                    "latency_ms": public.get("latency_ms"),
                    "last_frame_age_s": public.get("last_frame_age_s"),
                    "live": {
                        "persons": live_persons,
                        "vehicles": live_total - live_persons,
                        "total": live_total,
                    },
                    "history": {
                        "persons": hist_persons,
                        "vehicles": hist_total - hist_persons,
                        "total": hist_total,
                    },
                    "baseline": baseline,
                    "delta": delta,
                    "delta_pct": delta_pct,
                    "trend": trend,
                }
            )
            totals["live_persons"] += live_persons
            totals["live_vehicles"] += live_total - live_persons
            totals["history_persons"] += hist_persons
            totals["history_vehicles"] += hist_total - hist_persons
        totals["live"] = totals["live_persons"] + totals["live_vehicles"]
        totals["history"] = totals["history_persons"] + totals["history_vehicles"]
        return {
            "generated_at": now,
            "cluster": cluster or "all",
            "totals": totals,
            "cameras": rows,
        }

    # ------------------------------------------------------------------ links
    def cross_links(
        self,
        cluster: str | None = None,
        now: float | None = None,
        live_tracks: list[dict] | None = None,
    ) -> list[dict]:
        now = now or time.time()
        links: list[dict] = []
        tracks = self.cluster_tracks(cluster)
        by_id = {t["id"]: t for t in tracks}

        for ent in self.entities.values():
            siblings = [by_id[tid] for tid in ent.get("track_ids", []) if tid in by_id]
            if cluster in (None, "all"):
                scoped = siblings
            else:
                scoped = [t for t in siblings if t["cluster"] == cluster]
            scoped.sort(key=lambda t: float(t.get("started_at") or 0))
            if len(scoped) < 2:
                continue
            nodes = [
                {
                    "track_id": t["id"],
                    "camera_id": t["camera_id"],
                    "camera_name": self.cameras.get(t["camera_id"], {}).get("name", t["camera_id"]),
                    "lat": t["lat"],
                    "lon": t["lon"],
                    "started_at": t.get("started_at"),
                    "source": "archive",
                    "label": "ARCHIVE",
                }
                for t in scoped
            ]
            coords = [[n["lon"], n["lat"]] for n in nodes]
            distance = sum(
                _haversine_m(coords[i][1], coords[i][0], coords[i + 1][1], coords[i + 1][0])
                for i in range(len(coords) - 1)
            )
            dt = abs(float(nodes[-1]["started_at"] or 0) - float(nodes[0]["started_at"] or 0))
            links.append(
                {
                    "id": f"archive:{ent['entity_id']}",
                    "entity_id": ent["entity_id"],
                    "source": "archive",
                    "label": "ARCHIVE",
                    "class_name": ent.get("class_name"),
                    "track_ids": [n["track_id"] for n in nodes],
                    "cameras": [n["camera_id"] for n in nodes],
                    "coordinates": coords,
                    "nodes": nodes,
                    "score": ent.get("score", ent.get("cosine")),
                    "cosine": ent.get("cosine"),
                    "distance_m": round(float(ent.get("distance_m") or distance), 1),
                    "dt_s": round(float(ent.get("dt_s") or dt), 2),
                    "travel_s": round(dt, 2),
                }
            )

        live = live_tracks if live_tracks is not None else self.live.snapshot(cluster)
        pairs: list[tuple[float, dict, dict]] = []
        for i, a in enumerate(live):
            for b in live[i + 1:]:
                if a["camera_id"] == b["camera_id"]:
                    continue
                a_person = a["class_name"] == "person"
                b_person = b["class_name"] == "person"
                if a_person != b_person:
                    continue
                distance = _haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
                if distance > 220:
                    continue
                dt = abs(float(a.get("started_at") or 0) - float(b.get("started_at") or 0))
                if dt > 15:
                    continue
                score = 1.0 / (1.0 + distance / 120.0)
                pairs.append((score, a, b))
        pairs.sort(key=lambda p: -p[0])
        used: set[str] = set()
        for score, a, b in pairs:
            if a["id"] in used or b["id"] in used:
                continue
            used.update({a["id"], b["id"]})
            first, second = (
                (a, b) if float(a.get("started_at") or 0) <= float(b.get("started_at") or 0) else (b, a)
            )
            distance = _haversine_m(first["lat"], first["lon"], second["lat"], second["lon"])
            dt = abs(float(second.get("started_at") or 0) - float(first.get("started_at") or 0))
            links.append(
                {
                    "id": f"live:{first['id']}|{second['id']}",
                    "entity_id": f"live:{first['id']}|{second['id']}",
                    "source": "live",
                    "label": "LIVE",
                    "class_name": first["class_name"],
                    "track_ids": [first["id"], second["id"]],
                    "cameras": [first["camera_id"], second["camera_id"]],
                    "coordinates": [
                        [first["lon"], first["lat"]],
                        [second["lon"], second["lat"]],
                    ],
                    "nodes": [
                        {
                            "track_id": first["id"],
                            "camera_id": first["camera_id"],
                            "camera_name": first.get("camera_name"),
                            "lat": first["lat"],
                            "lon": first["lon"],
                            "started_at": first.get("started_at"),
                            "source": "live",
                            "label": "LIVE",
                        },
                        {
                            "track_id": second["id"],
                            "camera_id": second["camera_id"],
                            "camera_name": second.get("camera_name"),
                            "lat": second["lat"],
                            "lon": second["lon"],
                            "started_at": second.get("started_at"),
                            "source": "live",
                            "label": "LIVE",
                        },
                    ],
                    "score": round(score, 3),
                    "cosine": None,
                    "distance_m": round(distance, 1),
                    "dt_s": round(dt, 2),
                    "travel_s": round(dt, 2),
                    "matched_at": now,
                }
            )
            if len([link for link in links if link["source"] == "live"]) >= 12:
                break
        return links

    # ------------------------------------------------------------------ tracks
    def track_detail(self, track_id: str) -> dict | None:
        if track_id.startswith("live:"):
            live = self.live.detail(track_id)
            if live:
                cam = self.cameras.get(live["camera_id"], {})
                return {
                    **live,
                    "camera_name": cam.get("name", live["camera_id"]),
                    "entity": None,
                    "path": [
                        {
                            "track_id": live["id"],
                            "camera_id": live["camera_id"],
                            "camera_name": cam.get("name", live["camera_id"]),
                            "lat": live["lat"],
                            "lon": live["lon"],
                            "last_lat": live["last_lat"],
                            "last_lon": live["last_lon"],
                            "started_at": live["started_at"],
                            "duration": live["duration"],
                            "confidence": live["confidence"],
                        }
                    ],
                }
        tr = next((t for t in self.tracks if t["id"] == track_id), None)
        if not tr:
            return None
        siblings = [t for t in self.tracks if t["entity_id"] == tr["entity_id"]]
        cameras = []
        for s in sorted(siblings, key=lambda x: x["started_at"]):
            cam = self.cameras.get(s["camera_id"], {})
            cameras.append(
                {
                    "track_id": s["id"],
                    "camera_id": s["camera_id"],
                    "camera_name": cam.get("name", s["camera_id"]),
                    "lat": s["lat"],
                    "lon": s["lon"],
                    "last_lat": s["last_lat"],
                    "last_lon": s["last_lon"],
                    "started_at": s["started_at"],
                    "duration": s["duration"],
                    "confidence": s["confidence"],
                }
            )
        return {
            **{k: v for k, v in tr.items() if not k.startswith("_")},
            "camera_name": self.cameras.get(tr["camera_id"], {}).get("name"),
            "source": "archive",
            "label": "ARCHIVE",
            "is_live": False,
            "timestamp": tr.get("started_at"),
            "age_s": round(max(0.0, time.time() - float(tr.get("started_at") or time.time())), 1),
            "entity": self.entities.get(tr["entity_id"]),
            "path": cameras,
        }

    # ------------------------------------------------------------------ search
    def _ensure_search_index(self) -> None:
        with self._search_lock:
            if self._search is None and self._search_error is None:
                try:
                    from pipeline.siglip_search import SearchIndex

                    self._search = SearchIndex.load(SEARCH_INDEX_PATH)
                except Exception as exc:  # noqa: BLE001
                    self._search_error = str(exc)[:300]

    def search(
        self,
        query: str,
        k: int = 10,
        cluster: str | None = None,
        mode: str = "all",
        window: str = "all",
        sort: str = "relevance",
    ) -> dict:
        started = time.time()
        now = time.time()
        results: list[dict] = []
        error = None

        if mode in ("all", "live"):
            for track in self.live.snapshot(cluster):
                if not live_class_matches(query, track["class_name"]):
                    continue
                cam = self.cameras.get(track["camera_id"], {})
                results.append(
                    {
                        "track_id": track["id"],
                        "entity_id": track["entity_id"],
                        "camera_id": track["camera_id"],
                        "camera_name": cam.get("name") or track.get("camera_name") or track["camera_id"],
                        "cluster": track["cluster"],
                        "class_name": track["class_name"],
                        "t": track["t"],
                        "timestamp": track.get("started_at"),
                        "lat": track["lat"],
                        "lon": track["lon"],
                        "crop": f"/api/cameras/{track['camera_id']}/frame",
                        "score": round(min(0.99, 0.62 + 0.36 * float(track.get("confidence") or 0)), 4),
                        "source": "live",
                        "bbox": track.get("bbox"),
                        "duration": track.get("duration"),
                        "match_reasons": [track["class_name"]],
                        "appearance": "live class",
                    }
                )

        if mode in ("all", "historical"):
            self._ensure_search_index()
            if self._search is None:
                error = self._search_error or "no index"
            else:
                try:
                    raw = self._search.search(
                        query,
                        k=max(k * 4, 40),
                        cluster=None if cluster in (None, "all") else cluster,
                    )
                    for item in raw:
                        cam = self.cameras.get(item["camera_id"], {})
                        results.append(
                            {
                                **item,
                                "camera_name": cam.get("name", item["camera_id"]),
                                "source": "archive",
                                "timestamp": item.get("t"),
                            }
                        )
                except Exception as exc:  # noqa: BLE001
                    error = str(exc)[:300]

        full = filter_results(results, mode=mode, window=window, sort=sort, now=now, k=1000)
        spec = parse_nl_query(query)
        top = full[:k]
        payload = {
            "query": query,
            "cluster": cluster or "all",
            "mode": mode,
            "window": window,
            "sort": sort,
            "parsed": {
                "colors": spec.colors,
                "classes": spec.classes,
                "accessories": spec.accessories,
            },
            "results": top,
            "highlights": search_highlights(top),
            "counts": source_counts(full),
            "took_ms": round((time.time() - started) * 1000, 1),
        }
        if self._search is not None:
            payload["model"] = self._search.model_name
        if error:
            payload["error"] = error
        return payload

    def health(self) -> dict:
        return {
            "ok": True,
            "mode": "replay",
            "phase": 3,
            "tracks": len(self.tracks),
            "entities": len(self.entities),
            "trajectories": len(self.trajectories),
            "cameras": len(self.cameras),
            "clusters": len(self.cluster_meta),
            "search_index": SEARCH_INDEX_PATH.exists(),
            "live": self.live.health(),
            "global_catalog": self.catalog_health(),
            "anomalies": self.anomalies.snapshot(None)["enabled"],
            "replay_loaded_at": self.loaded_at,
            "uptime_s": round(time.time() - self.loaded_at, 1),
        }


state = RadarState()
