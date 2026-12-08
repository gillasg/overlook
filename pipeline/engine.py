"""Core pipeline: detect -> ByteTrack -> homography -> Re-ID -> search."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from ingest.sources import ROOT, SAMPLES_DIR, TRACKS_PATH, camera_by_id, iter_cameras, load_config

from .appearance import build_embedder
from .detector import YoloByteTracker
from .geo import camera_from_config, haversine_m
from .reid_graph import build_trajectories
from .siglip_search import SearchIndex, SearchItem, SiglipEmbedder
from .text_search import describe_attributes

CROPS_DIR = ROOT / "data" / "crops"
SEARCH_INDEX_PATH = ROOT / "data" / "tracks" / "search_index.json"


@dataclass
class CameraTracks:
    camera: dict
    frames: list[np.ndarray]
    meta_path: Path | None = None
    tracks: list[dict] = field(default_factory=list)
    persons: int = 0
    vehicles: int = 0
    raw_detections: int = 0
    notes: list[str] = field(default_factory=list)


def load_sample_cameras(cluster: str | None = None, samples_dir: Path | None = None) -> list[CameraTracks]:
    samples_dir = Path(samples_dir or SAMPLES_DIR)
    config = load_config()
    wanted = {c["id"] for c in iter_cameras(cluster, config)}
    out: list[CameraTracks] = []
    for meta_path in sorted(samples_dir.glob("*/meta.json")):
        meta = json.loads(meta_path.read_text())
        cam_id = meta.get("camera_id")
        if cam_id not in wanted:
            continue
        cam = camera_by_id(cam_id, config)
        frames = []
        if "frames" in meta and meta["frames"]:
            for f in meta["frames"]:
                img = cv2.imread(str(meta_path.parent / f["file"]))
                if img is not None:
                    frames.append(img)
        elif (meta_path.parent / "still.jpg").exists():
            img = cv2.imread(str(meta_path.parent / "still.jpg"))
            if img is not None:
                frames = [img]
        if not frames:
            continue
        if meta.get("proxy_required") is False and len(frames) == 1:
            frames = frames * 2
        out.append(
            CameraTracks(
                camera={**cam, "cluster": meta.get("cluster", cam.get("cluster"))},
                frames=frames,
                meta_path=meta_path,
            )
        )
    return out


def _extract_crop(frame: np.ndarray, det_xyxy, pad: float = 0.08) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = det_xyxy
    bw, bh = x2 - x1, y2 - y1
    x1 = int(max(0, x1 - bw * pad))
    y1 = int(max(0, y1 - bh * pad))
    x2 = int(min(w, x2 + bw * pad))
    y2 = int(min(h, y2 + bh * pad))
    x2, y2 = max(x2, x1 + 4), max(y2, y1 + 4)
    crop = frame[y1:y2, x1:x2].copy()
    return crop, (x1, y1, x2, y2)


def _save_crop(crop: np.ndarray, path: Path, max_w: int = 256, max_h: int = 320) -> None:
    h, w = crop.shape[:2]
    scale = min(max_w / max(w, 1), max_h / max(h, 1), 1.0)
    if scale < 1.0:
        crop = cv2.resize(crop, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), crop, [cv2.IMWRITE_JPEG_QUALITY, 85])


def process_camera(
    ct: CameraTracks,
    *,
    device: str | None = None,
    max_tracks: int = 60,
    min_observations: int = 2,
    embedder=None,
    write_crops: bool = True,
) -> list[dict]:
    cam = ct.camera
    H = camera_from_config(cam)
    frame_h, frame_w = ct.frames[0].shape[:2]
    # Config homographies are expressed at the camera's native resolution, while samples
    # and live frames may be decoded smaller. Scale foot pixels before projecting so the
    # radar never silently doubles a walking distance.
    pose = cam.get("pose") or {}
    scale_x = float(pose.get("image_w") or frame_w) / max(1, frame_w)
    scale_y = float(pose.get("image_h") or frame_h) / max(1, frame_h)
    # Wide establishing shots need a larger inference canvas to see 20-40 px people.
    imgsz = 1920 if max(frame_w, frame_h) >= 1600 else 960
    tracker = YoloByteTracker(device=device, imgsz=imgsz, conf=0.25)
    base_ts = time.time()
    # Prefer the real capture timestamp from the sample metadata for honest replay clocks.
    meta_path = ct.meta_path or (SAMPLES_DIR / cam["id"] / "meta.json")
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
            base_ts = meta.get("capture_started_at", meta.get("captured_at", base_ts))
        except Exception:  # noqa: BLE001
            pass
    fps = 2.0
    kind = cam["source"]["kind"]
    max_ground = 120.0 if kind == "nyc_dot_jpeg" else (420.0 if kind == "caltrans_hls" else 220.0)
    acc: dict[int, dict] = {}

    for fi, frame in enumerate(ct.frames):
        dets = tracker.update(frame)
        ct.raw_detections += len(dets)
        for det in dets:
            if det.track_id < 0:
                continue
            px, py = det.foot
            if not (0 <= px < frame_w and 0 <= py < frame_h):
                continue
            lat, lon = H.project_latlng(px * scale_x, py * scale_y)
            if not (math.isfinite(lat) and math.isfinite(lon)):
                continue
            if haversine_m(cam["lat"], cam["lon"], lat, lon) > max_ground:
                continue
            t = fi / fps
            rec = acc.setdefault(
                det.track_id,
                {
                    "track_id": det.track_id,
                    "class_name": det.cls_name,
                    "observations": [],
                    "best_conf": 0.0,
                    "best_area": 0.0,
                    "best_crop": None,
                    "best_xyxy": det.xyxy,
                },
            )
            rec["observations"].append(
                {"t": round(t, 3), "lat": round(lat, 8), "lon": round(lon, 8), "px": [round(px, 1), round(py, 1)]}
            )
            score = det.area * det.conf
            if score > rec["best_area"] * rec["best_conf"]:
                crop, box = _extract_crop(frame, det.xyxy)
                rec["best_crop"] = crop
                rec["best_xyxy"] = box
                rec["best_area"] = det.area
                rec["best_conf"] = det.conf

    tracks = []
    for tid, rec in acc.items():
        if len(rec["observations"]) < min_observations:
            continue
        if rec["best_crop"] is None:
            continue
        crop_path = CROPS_DIR / cam["cluster"] / cam["id"] / f"{tid}.jpg"
        if write_crops:
            _save_crop(rec["best_crop"], crop_path)
            rel_crop = str(crop_path.relative_to(ROOT / "data"))
        else:
            rel_crop = ""
        obs = sorted(rec["observations"], key=lambda o: o["t"])
        first = obs[0]
        start_rel = 0.0
        track = {
            "id": f"{cam['id']}:{tid}",
            "entity_id": f"{cam['id']}:{tid}",
            "camera_id": cam["id"],
            "cluster": cam["cluster"],
            "class_name": rec["class_name"],
            "confidence": round(rec["best_conf"], 3),
            "started_at": round(base_ts + first["t"], 3),
            "duration": round(obs[-1]["t"] - first["t"], 3),
            "observations": [
                {**o, "t": round(o["t"] - first["t"], 3)} for o in obs
            ],
            "lat": first["lat"],
            "lon": first["lon"],
            "last_lat": obs[-1]["lat"],
            "last_lon": obs[-1]["lon"],
            "crop": rel_crop,
            "bbox": [round(v, 1) for v in rec["best_xyxy"]],
            "frame_size": [frame_w, frame_h],
            "source_kind": cam["source"]["kind"],
            "_crop_bgr": rec["best_crop"],
            "_start_rel": start_rel,
        }
        tracks.append(track)

    # Prefer long-lived, high-confidence tracks; keep the replay small and useful.
    tracks.sort(key=lambda t: (len(t["observations"]), t["confidence"]), reverse=True)
    tracks = tracks[:max_tracks]

    if embedder is not None:
        for tr in tracks:
            if tr.get("_crop_bgr") is None:
                continue
            try:
                tr["_embedding"] = embedder.embed_bgr(tr["_crop_bgr"])
            except Exception as exc:  # noqa: BLE001
                ct.notes.append(f"appearance backend failed: {exc}")
                tr["_embedding"] = None

    ct.persons = sum(1 for t in tracks if t["class_name"] == "person")
    ct.vehicles = len(tracks) - ct.persons
    ct.tracks = tracks
    return tracks


def match_cross_camera(tracks: list[dict], *, cos_threshold: float = 0.50) -> list[dict]:
    """Mutual-best spatio-temporal corridor matcher (baseline, deliberately conservative).

    A pair must have a plausible appearance similarity, be from different cameras in the
    same cluster, be close enough on the ground, and (when timestamps are far enough
    apart) imply a walking-speed trip. Matches are candidates, not identities; the UI
    labels them as handoff candidates.
    """
    persons = [t for t in tracks if t["class_name"] == "person" and t.get("_embedding")]
    pairs = []
    for i in range(len(persons)):
        a = persons[i]
        for j in range(i + 1, len(persons)):
            b = persons[j]
            if a["cluster"] != b["cluster"] or a["camera_id"] == b["camera_id"]:
                continue
            ea = np.asarray(a["_embedding"], dtype="float32")
            eb = np.asarray(b["_embedding"], dtype="float32")
            sim = float(ea @ eb / (np.linalg.norm(ea) * np.linalg.norm(eb) + 1e-9))
            if sim < cos_threshold:
                continue
            dt = abs(a["started_at"] - b["started_at"])
            d = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
            if d > 320:
                continue
            if dt > 4.0:
                speed = d / dt
                if speed < 0.25 or speed > 3.2:
                    continue
            score = sim + 0.15 * math.exp(-dt / 120.0) - 0.00025 * d
            pairs.append((score, sim, d, dt, a, b))
    pairs.sort(key=lambda p: p[0], reverse=True)

    used: set[str] = set()
    matches = []
    for score, sim, d, dt, a, b in pairs:
        if a["id"] in used or b["id"] in used:
            continue
        used.add(a["id"])
        used.add(b["id"])
        entity = f"E{len(matches) + 1:03d}"
        a["entity_id"] = entity
        b["entity_id"] = entity
        matches.append(
            {
                "entity_id": entity,
                "track_ids": [a["id"], b["id"]],
                "cameras": [a["camera_id"], b["camera_id"]],
                "class_name": "person",
                "score": round(score, 4),
                "cosine": round(sim, 4),
                "distance_m": round(d, 1),
                "dt_s": round(dt, 2),
                "label": "handoff_candidate",
            }
        )
    return matches


def run(
    cluster: str = "all",
    *,
    device: str | None = None,
    max_tracks: int = 60,
    samples_dir: Path | None = None,
    output: Path | None = None,
    search_index_path: Path | None = None,
    write_crops: bool = True,
    build_search: bool = True,
    verbose: bool = True,
) -> dict:
    config = load_config()
    cams = load_sample_cameras(cluster, samples_dir)
    if not cams:
        raise SystemExit(
            f"no captured samples found under {samples_dir or SAMPLES_DIR}; "
            "run `python -m ingest.capture_samples --cluster all` first"
        )
    embedder = build_embedder(device=device)
    all_tracks: list[dict] = []
    camera_summary = {}
    t0 = time.time()
    for ct in cams:
        started = time.time()
        tracks = process_camera(
            ct, device=device, max_tracks=max_tracks, embedder=embedder, write_crops=write_crops
        )
        all_tracks.extend(tracks)
        camera_summary[ct.camera["id"]] = {
            "name": ct.camera["name"],
            "cluster": ct.camera["cluster"],
            "frames_processed": len(ct.frames),
            "raw_detections": ct.raw_detections,
            "tracks": len(tracks),
            "persons": ct.persons,
            "vehicles": ct.vehicles,
            "seconds": round(time.time() - started, 2),
            "notes": ct.notes,
        }
        if verbose:
            print(
                f"  {ct.camera['id']:28s} {len(ct.frames):2d} frames  "
                f"{ct.raw_detections:3d} dets  {len(tracks):2d} tracks "
                f"({ct.persons}p/{ct.vehicles}v)  {time.time() - started:.1f}s"
            )

    camera_names = {c["id"]: c["name"] for c in iter_cameras(None, config)}
    trajectories = build_trajectories(all_tracks, camera_names=camera_names)
    by_track = {t["id"]: t for t in all_tracks}
    for trajectory in trajectories:
        for track_id in trajectory["track_ids"]:
            if track_id in by_track:
                by_track[track_id]["entity_id"] = trajectory["entity_id"]
    matches = trajectories

    # Build the plain-English search index from the track crops.
    search_idx = SearchIndex()
    if all_tracks and build_search:
        crops = [t["_crop_bgr"] for t in all_tracks if t.get("_crop_bgr") is not None]
        indexed_tracks = [t for t in all_tracks if t.get("_crop_bgr") is not None]
        embs: list[list[float]] = [[] for _ in indexed_tracks]
        model_name = "attributes"
        try:
            siglip = SiglipEmbedder(device=device)
            embs = siglip.embed_images(crops, batch_size=8).tolist()
            model_name = siglip.model_name
        except Exception as exc:  # noqa: BLE001
            if verbose:
                print(f"  SigLIP unavailable, using measured attributes: {str(exc)[:120]}")
        search_idx = SearchIndex(model_name=model_name)
        for tr, emb in zip(indexed_tracks, embs):
            search_idx.add(
                SearchItem(
                    track_id=tr["id"],
                    entity_id=tr["entity_id"],
                    camera_id=tr["camera_id"],
                    cluster=tr["cluster"],
                    class_name=tr["class_name"],
                    t=tr["started_at"],
                    lat=tr["lat"],
                    lon=tr["lon"],
                    crop=tr["crop"],
                    embedding=emb,
                    attrs=describe_attributes(tr["_crop_bgr"]),
                )
            )
        if verbose:
            print(f"  {model_name} indexed {len(search_idx.items)} crops")

    # Strip transient fields before serialising.
    for tr in all_tracks:
        tr.pop("_crop_bgr", None)
        tr.pop("_embedding", None)
        tr.pop("_start_rel", None)

    clusters = {}
    for name, c in config["clusters"].items():
        cl_tracks = [t for t in all_tracks if t["cluster"] == name]
        if not cl_tracks:
            continue
        clusters[name] = {
            "id": name,
            "name": c["name"],
            "city": c["city"],
            "center": c["center"],
            "duration": round(max((t["duration"] for t in cl_tracks), default=0.0) + 1.0, 2),
            "track_count": len(cl_tracks),
            "entity_count": len({t["entity_id"] for t in cl_tracks}),
            "camera_count": c["camera_count"],
        }

    out_path = Path(output or TRACKS_PATH)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": time.time(),
        "generated_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": "replay",
        "elapsed_s": round(time.time() - t0, 2),
        "tracks": all_tracks,
        "entities": matches,
        "trajectories": trajectories,
        "clusters": clusters,
        "cameras": camera_summary,
        "stats": {
            "tracks": len(all_tracks),
            "persons": sum(1 for t in all_tracks if t["class_name"] == "person"),
            "vehicles": sum(1 for t in all_tracks if t["class_name"] != "person"),
            "cross_camera_entities": len(trajectories),
            "trajectories": len(trajectories),
            "multi_camera_trajectories": sum(1 for t in trajectories if len(t["cameras"]) > 1),
            "search_items": len(search_idx.items),
        },
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    idx_path = Path(search_index_path or SEARCH_INDEX_PATH)
    if build_search:
        search_idx.save(idx_path)
    if verbose:
        print(
            f"wrote {out_path} ({len(all_tracks)} tracks, {len(matches)} cross-camera handoffs) "
            f"and {idx_path} ({len(search_idx.items)} items) in {time.time() - t0:.1f}s"
        )
    return payload
