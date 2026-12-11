"""Optional live NYC DOT overlay.

Two keyless DOT cameras are polled at ~1 fps, run through YOLOv11 + ByteTrack, projected
to GPS, and exposed alongside the replayed HD tracks. This is the honest "dot-matrix
witness" layer from the audit: live continuity and location, no identity claims.

The newest raw JPEG per camera is retained in memory so the in-app viewer can show the
actual live frame instead of a cached capture. Disable with ``OVERLOOK_LIVE=0``.

Four-model live wiring (opt-in): with ``OVERLOOK_FOUR_MODEL_LIVE=1`` the same
pollers run YOLO-Pose + ByteTrack and (when weights load) SigLIP 2 / DINO
embeddings plus the event-gated Qwen3-VL note, persisted to a SQLite
``TrackEvent`` store and served by ``/api/track-events``. Provenance is
per-event (``real`` | ``mock`` | ``detector-only``): on a GPU-less host the
``real`` attempt falls back to deterministic mock embeddings, labelled
``mock``, with the exact blocker recorded in the status payload — never
presented as a measurement. With the flag off (the default) the legacy
detector path runs unchanged.
"""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from envutil import env
from ingest.health import StatusRegistry
from ingest.nyc_dot import NYCDotPoller
from ingest.sources import ROOT, load_config
from pipeline.detector import YoloByteTracker
from pipeline.geo import camera_from_config, haversine_m
from pipeline.live_store import TrackEventStore
from pipeline.track_events import TrackEvent

LIVE_FRAME_TTL_S = 15.0
FOUR_MODEL_DB = ROOT / "data" / "track_events.db"


def _env_on(name: str) -> bool:
    raw = env(name)
    return raw is not None and raw.strip().lower() not in ("0", "false", "off", "no", "")


class MockEmbedder:
    """Deterministic stand-in embeddings for hosts without GPU weights.

    Vectors are a pure hash of the crop pixels, so the sink, store and API
    wiring can be exercised end-to-end offline. Every consumer must surface
    ``provenance="mock"``; text search is unavailable in mock mode (there is
    no real text encoder), which the API reports honestly.
    """

    def __init__(self, dim: int):
        self.dim = dim
        self.resolved_model = f"mock-hash-{dim}d"

    def embed_images(self, crops, batch_size: int = 8) -> np.ndarray:
        out = []
        for crop in crops:
            seed = int.from_bytes(hashlib.sha256(np.asarray(crop).tobytes()).digest()[:8], "little")
            rng = np.random.default_rng(seed)
            vec = rng.normal(size=self.dim).astype("float32")
            norm = float(np.linalg.norm(vec)) or 1.0
            out.append(vec / norm)
        return np.stack(out) if out else np.zeros((0, self.dim), dtype="float32")


def _crop(frame: np.ndarray, xyxy, pad: float = 0.08) -> np.ndarray:
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = xyxy
    bw, bh = x2 - x1, y2 - y1
    x1 = int(max(0, x1 - bw * pad)); y1 = int(max(0, y1 - bh * pad))
    x2 = int(min(w, x2 + bw * pad)); y2 = int(min(h, y2 + bh * pad))
    x2, y2 = max(x2, x1 + 4), max(y2, y1 + 4)
    return frame[y1:y2, x1:x2].copy()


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
        # Four-model live wiring (opt-in, default off so prod is unchanged).
        self.four_model_enabled = _env_on("FOUR_MODEL_LIVE")
        self.four_model_mode = (env("FOUR_MODEL_MODE", "mock") or "mock").strip().lower()
        self.four_model_qwen = _env_on("FOUR_MODEL_QWEN")
        self.store: TrackEventStore | None = None
        self._embed_lock = threading.Lock()
        self._siglip: Any = None
        self._dino: Any = None
        self._qwen: Any = None
        self._four_resolved: dict[str, str | None] = {
            "stage1_pose": None,
            "stage2a_siglip": None,
            "stage2b_dino": None,
            "stage3_qwen": None,
        }
        self._four_blocker: str | None = None
        self._four_provenance = "detector-only"
        self._embedded: set[tuple[str, int]] = set()
        if self.four_model_enabled:
            try:
                self.store = TrackEventStore(env("TRACK_EVENTS_DB", str(FOUR_MODEL_DB)) or FOUR_MODEL_DB)
            except Exception as exc:  # noqa: BLE001 - store failure must not kill the overlay
                self._four_blocker = f"track-event store unavailable: {str(exc)[:200]}"
                self.store = None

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

    def _shared_embedders(self):
        """Load (once) the shared SigLIP/DINO embedders for the live path.

        Returns ``(siglip, dino, provenance, blocker)``. In ``mock`` mode the
        deterministic hash embedders are used. In ``real`` mode any load
        failure falls back to mock with the exact blocker recorded.
        """
        with self._embed_lock:
            if self._siglip is not None:
                return self._siglip, self._dino, self._four_provenance, self._four_blocker
            if self.four_model_mode == "mock":
                self._siglip = MockEmbedder(768)
                self._dino = MockEmbedder(384)
                self._four_provenance = "mock"
                self._four_resolved["stage2a_siglip"] = self._siglip.resolved_model
                self._four_resolved["stage2b_dino"] = self._dino.resolved_model
                return self._siglip, self._dino, self._four_provenance, self._four_blocker
            try:
                from pipeline.four_model import DinoEmbedder, Siglip2Embedder

                self._siglip = Siglip2Embedder(device="cpu")
                try:
                    self._dino = DinoEmbedder(device="cpu")
                except Exception as exc:  # noqa: BLE001 - DINO is optional
                    self._four_blocker = f"DINO unavailable, SigLIP-only: {str(exc)[:200]}"
                    self._dino = MockEmbedder(384)
                self._four_provenance = "real"
                self._four_resolved["stage2a_siglip"] = self._siglip.resolved_model
                self._four_resolved["stage2b_dino"] = getattr(self._dino, "resolved_model", None)
                if self.four_model_qwen:
                    from pipeline.four_model import QwenVlTrigger

                    self._qwen = QwenVlTrigger(device="cpu", load_4bit=False)
                return self._siglip, self._dino, self._four_provenance, self._four_blocker
            except Exception as exc:  # noqa: BLE001 - honest fallback, never a crash
                self._four_blocker = (
                    f"real embedders unavailable on this host ({str(exc)[:220]}); "
                    "using labelled mock embeddings"
                )
                self._siglip = MockEmbedder(768)
                self._dino = MockEmbedder(384)
                self._four_provenance = "mock"
                self._four_resolved["stage2a_siglip"] = self._siglip.resolved_model
                self._four_resolved["stage2b_dino"] = self._dino.resolved_model
                return self._siglip, self._dino, self._four_provenance, self._four_blocker

    def _ingest_pose_dets(self, cam: dict, H, dets, frame, now: float) -> None:
        """Project pose detections to GPS, embed new tracks, persist events."""
        siglip, dino, provenance, _blocker = self._shared_embedders()
        fresh = [d for d in dets if d.track_id >= 0 and (cam["id"], d.track_id) not in self._embedded]
        siglip_vecs: dict[int, list[float]] = {}
        dino_vecs: dict[int, list[float]] = {}
        if fresh:
            crops = [_crop(frame, d.xyxy) for d in fresh]
            try:
                for det, vec in zip(fresh, siglip.embed_images(crops)):
                    siglip_vecs[det.track_id] = [float(v) for v in vec]
            except Exception:  # noqa: BLE001 - embedding failure leaves the field None
                pass
            if dino is not None:
                try:
                    for det, vec in zip(fresh, dino.embed_images(crops)):
                        dino_vecs[det.track_id] = [float(v) for v in vec]
                except Exception:  # noqa: BLE001
                    pass
            for det in fresh:
                self._embedded.add((cam["id"], det.track_id))
        for det in dets:
            if det.track_id < 0:
                continue
            px, py = det.foot
            lat, lon = H.project_latlng(px, py)
            if haversine_m(cam["lat"], cam["lon"], lat, lon) > 120:
                continue
            ev = TrackEvent(
                cam_id=cam["id"],
                track_id=det.track_id,
                ts=now,
                class_name=det.cls_name,
                bbox=[float(v) for v in det.xyxy],
                pose=det.pose,
                siglip_vec=siglip_vecs.get(det.track_id),
                dino_vec=dino_vecs.get(det.track_id),
                confidence=float(det.conf),
                frame_size=[int(frame.shape[1]), int(frame.shape[0])],
            )
            if self._qwen is not None and det.track_id in siglip_vecs:
                try:
                    ev.vlm_note = self._qwen.summarize(_crop(frame, det.xyxy))
                except Exception:  # noqa: BLE001 - VLM stays optional
                    ev.vlm_note = None
            if self.store is not None:
                try:
                    self.store.record(ev, provenance=provenance)
                except Exception:  # noqa: BLE001 - sink failure must not kill the overlay
                    pass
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
                        "frame_size": [int(frame.shape[1]), int(frame.shape[0])],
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
                        "bbox": list(det.xyxy),
                        "pose": det.pose,
                        "vlm_note": ev.vlm_note if ev.vlm_note is not None else rec.get("vlm_note"),
                        "model_provenance": provenance,
                        "siglip_available": det.track_id in siglip_vecs or bool(rec.get("siglip_available")),
                        "dino_available": det.track_id in dino_vecs or bool(rec.get("dino_available")),
                    }
                )
                rec["observations"].append(
                    {"t": round(now - rec["started_at"], 2), "lat": lat, "lon": lon, "px": [px, py]}
                )
                rec["observations"] = rec["observations"][-60:]

    def _run_camera(self, cam: dict) -> None:
        status = self._status.get(cam["id"], "nyc_dot_jpeg")
        poller = NYCDotPoller(cam, poll_interval_s=1.0, status=status)
        tracker = None
        pose_tracker = None
        try:
            if self.four_model_enabled:
                try:
                    from pipeline.four_model import PoseByteTracker

                    # No explicit device: PoseByteTracker defaults to
                    # OVERLOOK_POSE_DEVICE or the preferred accelerator
                    # (cuda > mps > cpu; verified MPS-clean on the MacBook).
                    pose_tracker = PoseByteTracker(imgsz=640, conf=0.25)
                    self._four_resolved["stage1_pose"] = pose_tracker.resolved_weights
                    self._shared_embedders()
                except Exception as exc:  # noqa: BLE001 - fall back to the legacy detector
                    self._four_blocker = f"pose tracker unavailable, legacy detector in use: {str(exc)[:200]}"
                    pose_tracker = None
            if pose_tracker is None:
                tracker = YoloByteTracker(imgsz=640, conf=0.25)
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
                    if pose_tracker is not None:
                        self._ingest_pose_dets(cam, H, pose_tracker.update(img), img, now)
                        with self._lock:
                            stale = [k for k, v in self._tracks.items() if v["camera_id"] == cam["id"] and now - v["last_seen"] > 8]
                            for k in stale:
                                del self._tracks[k]
                        continue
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

    def fresh_ids(self, ttl_s: float = LIVE_FRAME_TTL_S) -> set[str]:
        """Camera ids holding a frame younger than ``ttl_s``, in one lock pass.

        Used by the overview tally so a 19k-camera registry does not take a lock
        per camera; the per-camera view still uses ``has_frame``.
        """
        if not self.enabled:
            return set()
        now = time.time()
        with self._lock:
            return {
                cid
                for cid, frame in self._frames.items()
                if now - float(frame.get("fetched_at") or 0) <= ttl_s
            }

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
                        "pose": rec.get("pose"),
                        "vlm_note": rec.get("vlm_note"),
                        "model_provenance": rec.get("model_provenance", "detector-only"),
                        "appearance": (
                            "mock-embeddings"
                            if rec.get("model_provenance") == "mock"
                            else "real embeddings"
                            if rec.get("model_provenance") == "real"
                            else "unavailable"
                        ),
                        "siglip_available": bool(rec.get("siglip_available")),
                        "dino_available": bool(rec.get("dino_available")),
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

    def track_events(self, cam_id: str | None = None, limit: int = 200) -> list[dict]:
        if self.store is None:
            return []
        return self.store.latest_by_track(cam_id=cam_id, limit=limit)

    def four_model_status(self) -> dict:
        status: dict[str, Any] = {
            "enabled": self.four_model_enabled,
            "mode": self.four_model_mode if self.four_model_enabled else None,
            "provenance": self._four_provenance if self.four_model_enabled else "detector-only",
            "resolved": dict(self._four_resolved),
            "blocker": self._four_blocker,
            "qwen_enabled": self.four_model_qwen,
            "store": self.store.health() if self.store else {"db_path": None, "events": 0},
        }
        return status

    def health(self) -> dict:
        return {
            "enabled": self.enabled,
            "cameras": [c["id"] for c in self.cameras],
            "tracks": len(self.snapshot(None)),
            "frames": len(self._frames),
            "error": self.error,
            "four_model": self.four_model_status(),
        }
