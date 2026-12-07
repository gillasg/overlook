"""Optional live NYC DOT overlay.

Two keyless DOT cameras are polled at ~1 fps, run through YOLOv11 + ByteTrack, projected
to GPS, and exposed alongside the replayed HD tracks. This is the honest "dot-matrix
witness" layer from the audit: live continuity and location, no identity claims.

The newest raw JPEG per camera is retained in memory so the in-app viewer can show the
actual live frame instead of a cached capture. Disable with ``OVERLOOK_LIVE=0``.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from ingest.health import StatusRegistry
from ingest.nyc_dot import NYCDotPoller
from ingest.sources import load_config
from pipeline.detector import YoloByteTracker
from pipeline.geo import camera_from_config, haversine_m

LIVE_FRAME_TTL_S = 15.0


class LiveDotTracker:
    def __init__(self, cluster: str = "times_square", max_cameras: int = 2):
        self.cluster = cluster
        self.max_cameras = max_cameras
        self.enabled = False
        self.error: str | None = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._tracks: dict[str, dict] = {}
        self._frames: dict[str, dict] = {}
        self._status = StatusRegistry(Path("/tmp/overlook_live_status.json"))
        self.cameras: list[dict] = []

    def start(self) -> None:
        if self.enabled:
            return
        try:
            config = load_config()
            dot = [
                cam
                for cam in config["clusters"][self.cluster]["cameras"]
                if cam["source"]["kind"] == "nyc_dot_jpeg"
            ][: self.max_cameras]
            if not dot:
                self.error = "no NYC DOT cameras in cluster"
                return
            self.cameras = dot
            for cam in dot:
                t = threading.Thread(target=self._run_camera, args=(cam,), daemon=True, name=f"live-{cam['id']}")
                t.start()
                self._threads.append(t)
            self.enabled = True
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)[:300]

    def _run_camera(self, cam: dict) -> None:
        status = self._status.get(cam["id"], "nyc_dot_jpeg")
        poller = NYCDotPoller(cam, poll_interval_s=1.0, status=status)
        tracker = None
        try:
            tracker = YoloByteTracker(device="cpu", imgsz=640, conf=0.25)
            H = camera_from_config(cam)
            while not self._stop.is_set():
                try:
                    frame = poller.fetch()
                    now = time.time()
                    with self._lock:
                        self._frames[cam["id"]] = {
                            "jpeg": frame.jpeg,
                            "fetched_at": now,
                            "width": frame.width,
                            "height": frame.height,
                            "sha256": frame.sha256,
                            "latency_ms": frame.meta.get("latency_ms"),
                        }
                    if not frame.changed:
                        time.sleep(0.35)
                        continue
                    img = frame.to_bgr()
                    for det in tracker.update(img):
                        if det.track_id < 0:
                            continue
                        px, py = det.foot
                        lat, lon = H.project_latlng(px, py)
                        if haversine_m(cam["lat"], cam["lon"], lat, lon) > 120:
                            continue
                        tid = f"live:{cam['id']}:{det.track_id}"
                        with self._lock:
                            rec = self._tracks.get(tid)
                            if rec is None:
                                rec = {
                                    "id": tid,
                                    "entity_id": tid,
                                    "camera_id": cam["id"],
                                    "camera_name": cam.get("name", cam["id"]),
                                    "cluster": self.cluster,
                                    "class_name": det.cls_name,
                                    "confidence": det.conf,
                                    "started_at": now,
                                    "lat": lat,
                                    "lon": lon,
                                    "last_lat": lat,
                                    "last_lon": lon,
                                    "duration": 0.0,
                                    "crop": "",
                                    "bbox": list(det.xyxy),
                                    "frame_size": [frame.width, frame.height],
                                    "source": "live",
                                    "last_seen": now,
                                    "observations": [],
                                }
                                self._tracks[tid] = rec
                            rec.update(
                                {
                                    "confidence": max(rec["confidence"], det.conf),
                                    "last_lat": lat,
                                    "last_lon": lon,
                                    "last_seen": now,
                                    "duration": round(now - rec["started_at"], 2),
                                }
                            )
                            rec["observations"].append(
                                {"t": round(now - rec["started_at"], 2), "lat": lat, "lon": lon, "px": [px, py]}
                            )
                            rec["observations"] = rec["observations"][-60:]
                    with self._lock:
                        stale = [k for k, v in self._tracks.items() if v["camera_id"] == cam["id"] and now - v["last_seen"] > 8]
                        for k in stale:
                            del self._tracks[k]
                except Exception as exc:  # noqa: BLE001
                    status.mark_error(str(exc))
                    time.sleep(1.0)
        except Exception as exc:  # noqa: BLE001
            self.error = f"{cam['id']}: {exc}"[:300]
        finally:
            poller.close()

    # ----------------------------------------------------------------- frames
    @property
    def camera_ids(self) -> list[str]:
        return [c["id"] for c in self.cameras]

    def latest_frame(self, camera_id: str) -> dict | None:
        if not self.enabled:
            return None
        with self._lock:
            frame = self._frames.get(camera_id)
            return dict(frame) if frame else None

    def has_frame(self, camera_id: str, ttl_s: float = LIVE_FRAME_TTL_S) -> bool:
        frame = self.latest_frame(camera_id)
        return bool(frame and time.time() - float(frame.get("fetched_at") or 0) <= ttl_s)

    # ----------------------------------------------------------------- tracks
    def snapshot(self, cluster: str | None = None) -> list[dict]:
        if not self.enabled:
            return []
        if cluster not in (None, "all", self.cluster):
            return []
        now = time.time()
        out = []
        with self._lock:
            for rec in self._tracks.values():
                if now - rec["last_seen"] > 5:
                    continue
                frame = self._frames.get(rec["camera_id"], {})
                out.append(
                    {
                        "id": rec["id"],
                        "entity_id": rec["entity_id"],
                        "camera_id": rec["camera_id"],
                        "camera_name": rec.get("camera_name", rec["camera_id"]),
                        "cluster": rec["cluster"],
                        "class_name": rec["class_name"],
                        "confidence": round(rec["confidence"], 3),
                        "lat": round(rec["lat"], 7),
                        "lon": round(rec["lon"], 7),
                        "t": round(rec["duration"], 2),
                        "started_at": rec["started_at"],
                        "timestamp": rec["started_at"],
                        "last_seen": rec["last_seen"],
                        "age_s": round(max(0.0, now - rec["started_at"]), 1),
                        "duration": rec["duration"],
                        "active": True,
                        "crop": "",
                        "bbox": rec["bbox"],
                        "frame_size": rec.get("frame_size") or [frame.get("width"), frame.get("height")],
                        "source": "live",
                        "is_live": True,
                        "label": "LIVE",
                    }
                )
        return out

    def detail(self, track_id: str) -> dict | None:
        with self._lock:
            rec = self._tracks.get(track_id)
            if not rec:
                return None
            now = time.time()
            return {
                **rec,
                "online": True,
                "timestamp": rec["started_at"],
                "age_s": round(max(0.0, now - rec["started_at"]), 1),
                "is_live": True,
                "label": "LIVE",
            }

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.5)

    def health(self) -> dict:
        return {
            "enabled": self.enabled,
            "cameras": [c["id"] for c in self.cameras],
            "tracks": len(self.snapshot(None)),
            "frames": len(self._frames),
            "error": self.error,
        }
