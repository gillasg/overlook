"""Ingest a downloaded GPU-burst result into Overlook's live stores.

Consumes the ``events.json`` produced on Colab by
``scripts/colab_gpu_burst.py`` and writes it, honestly labelled, into:

1. ``data/track_events.db`` — the SQLite ``TrackEvent`` store
   (``pipeline.live_store.TrackEventStore``, the Q3 four-model live wiring),
   used by ``/api/track-events`` when ``OVERLOOK_FOUR_MODEL_LIVE=1`` and by
   ``GET /api/gpu/search`` over the real provider-burst rows.
2. ``data/tracks/search_index.json`` — the archive SigLIP index behind the
   main ``/api/search`` UI. The burst detections (real YOLO poses from the
   GPU) are cropped from the same sample frames and embedded with the
   index's own model (SigLIP-base) on CPU, because SigLIP 2 vectors live in
   a different embedding space and must never be mixed into that index.

Provenance rules (never upgraded): an event with a real SigLIP vector is
stored as ``real``; an event with only bbox/class is ``detector-only``;
events without a bbox are skipped and counted. Nothing is fabricated: if a
stage failed on the GPU, the corresponding field stays empty here too.

This module itself loads no GPU models and starts no Colab session: it is a
pure consumer of an already-downloaded burst result, run explicitly by an
operator (``python -m pipeline.gpu_ingest ...``) or by the burst endpoint
thread after a burst finishes.
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "track_events.db"
DEFAULT_INDEX = ROOT / "data" / "tracks" / "search_index.json"
DEFAULT_EVENTS = ROOT / "data" / "gpu_burst" / "events.json"


def _load_clusters() -> dict[str, dict]:
    cfg_path = ROOT / "config" / "clusters.json"
    try:
        data = json.loads(cfg_path.read_text())
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, dict] = {}
    for cluster_id, cluster in (data.get("clusters") or {}).items():
        for cam in cluster.get("cameras") or []:
            out[cam["id"]] = {**cam, "cluster": cluster_id}
    return out


def _sanitize(event: dict) -> dict[str, Any] | None:
    """Return a TrackEvent-ready dict, or None if the event is unusable."""
    bbox = event.get("bbox")
    if not bbox or len(bbox) != 4 or not event.get("class_name"):
        return None
    pose = event.get("pose")
    if pose is not None and (not isinstance(pose, list) or len(pose) != 17):
        pose = None
    out = {
        "cam_id": event.get("cam_id") or "unknown",
        "track_id": int(event.get("track_id", -1)),
        "ts": float(event.get("ts") or time.time()),
        "class_name": event["class_name"],
        "bbox": [float(v) for v in bbox],
        "pose": pose,
        "siglip_vec": event.get("siglip_vec"),
        "dino_vec": event.get("dino_vec"),
        "zone_id": event.get("zone_id"),
        "vlm_note": event.get("vlm_note"),
        "confidence": float(event.get("confidence") or 0.0),
        "frame_size": event.get("frame_size"),
    }
    if out["track_id"] < 0:
        return None
    return out


def _provenance(clean: dict[str, Any]) -> str:
    return "real" if clean.get("siglip_vec") else "detector-only"


def _project_latlon(cam: dict | None, clean: dict[str, Any]) -> tuple[float, float]:
    if cam is not None:
        try:
            from .geo import camera_from_config

            H = camera_from_config(cam)
            bbox = clean["bbox"]
            px, py = (bbox[0] + bbox[2]) / 2.0, bbox[3]
            lat, lon = H.project_latlng(px, py)
            return round(float(lat), 7), round(float(lon), 7)
        except Exception:  # noqa: BLE001 - camera coords are the honest fallback
            pass
        return round(float(cam.get("lat", 0.0)), 7), round(float(cam.get("lon", 0.0)), 7)
    return 0.0, 0.0


def _cross_cam_pairs(events: list[dict]) -> list[dict]:
    from .track_events import cosine

    first: dict[tuple[str, int], dict] = {}
    for ev in events:
        first.setdefault((ev["cam_id"], ev["track_id"]), ev)
    uniq = [e for e in first.values() if e.get("dino_vec")]
    pairs = []
    for i in range(len(uniq)):
        for j in range(i + 1, len(uniq)):
            if uniq[i]["cam_id"] == uniq[j]["cam_id"]:
                continue
            pairs.append(
                {
                    "a": f"{uniq[i]['cam_id']}:{uniq[i]['track_id']}",
                    "b": f"{uniq[j]['cam_id']}:{uniq[j]['track_id']}",
                    "dino_cosine": round(cosine(uniq[i].get("dino_vec"), uniq[j].get("dino_vec")), 4),
                    "siglip_cosine": round(
                        cosine(uniq[i].get("siglip_vec"), uniq[j].get("siglip_vec")), 4
                    ),
                }
            )
    pairs.sort(key=lambda row: row["dino_cosine"], reverse=True)
    return pairs[:10]


def _append_to_search_index(
    raw_events: list[dict],
    clean_events: list[dict],
    index_path: Path,
    *,
    embedder_factory: Callable[[], Any] | None = None,
) -> dict:
    """Append burst detections to the archive index in its own embedding space."""
    from .siglip_search import SearchIndex, SearchItem

    raw_by_key = {
        (e.get("cam_id"), e.get("track_id"), e.get("frame_file")): e for e in raw_events
    }
    clusters = _load_clusters()
    index = SearchIndex.load(index_path) if index_path.exists() else SearchIndex()
    model_name = index.model_name
    existing = {it.track_id for it in index.items}

    crops: list[Any] = []
    pending: list[tuple[dict, dict, Any]] = []
    import cv2

    for clean in clean_events:
        raw = raw_by_key.get((clean["cam_id"], clean["track_id"], None))
        # frame_file lives on the raw record; match the newest raw for the track.
        if raw is None:
            candidates = [
                e
                for e in raw_events
                if e.get("cam_id") == clean["cam_id"] and e.get("track_id") == clean["track_id"]
            ]
            raw = candidates[0] if candidates else {}
        track_id = f"{clean['cam_id']}:gpu{clean['track_id']}"
        if track_id in existing:
            continue
        frame_file = raw.get("frame_file")
        if not frame_file:
            continue
        frame_path = ROOT / "data" / "samples" / clean["cam_id"] / frame_file
        frame = cv2.imread(str(frame_path))
        if frame is None:
            continue
        x1, y1, x2, y2 = [int(v) for v in clean["bbox"]]
        h, w = frame.shape[:2]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, max(x1 + 4, x2)), min(h, max(y1 + 4, y2))
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            continue
        pending.append((clean, raw, crop))
        crops.append(crop)

    added = 0
    if pending:
        factory = embedder_factory or (lambda: __import__("pipeline.siglip_search", fromlist=["SiglipEmbedder"]).SiglipEmbedder(model_name))
        try:
            embedder = factory()
            vecs = embedder.embed_images(crops)
        except Exception as exc:  # noqa: BLE001 - honest partial: DB ingest still stands
            return {"added": 0, "skipped_pending": len(pending), "error": str(exc)[:300]}
        for (clean, raw, _crop), vec in zip(pending, vecs):
            cam = clusters.get(clean["cam_id"])
            lat, lon = _project_latlon(cam, clean)
            attrs = dict(raw.get("attrs") or {})
            attrs["burst"] = "gpu-yolo-pose"
            if clean.get("vlm_note"):
                attrs["vlm_summary"] = str(clean["vlm_note"].get("summary") or "")[:200]
            index.add(
                SearchItem(
                    track_id=f"{clean['cam_id']}:gpu{clean['track_id']}",
                    entity_id=f"{clean['cam_id']}:gpu{clean['track_id']}",
                    camera_id=clean["cam_id"],
                    cluster=(cam or {}).get("cluster") or "unknown",
                    class_name=clean["class_name"],
                    t=float(clean["ts"]),
                    lat=lat,
                    lon=lon,
                    crop=f"/api/cameras/{clean['cam_id']}/frame",
                    embedding=[round(float(v), 5) for v in vec],
                    attrs=attrs,
                )
            )
            added += 1
        if index_path.exists():
            shutil.copy2(index_path, index_path.with_suffix(".json.bak"))
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index.save(index_path)
    return {"added": added, "model": model_name}


def ingest_events(
    events_path: Path | str,
    *,
    db_path: Path | str = DEFAULT_DB,
    index_path: Path | str = DEFAULT_INDEX,
    embed_index: bool = True,
    embedder_factory: Callable[[], Any] | None = None,
    clusters: dict[str, dict] | None = None,
) -> dict:
    from .live_store import TrackEventStore
    from .track_events import TrackEvent

    raw_events: list[dict] = json.loads(Path(events_path).read_text())
    if isinstance(raw_events, dict):
        raw_events = raw_events.get("events") or []
    clusters = clusters if clusters is not None else _load_clusters()

    store = TrackEventStore(db_path)
    report: dict[str, Any] = {
        "events_in": len(raw_events),
        "ingested": 0,
        "skipped_invalid": 0,
        "provenance": {},
        "per_cam": {},
        "per_cluster": {},
        "db_path": str(db_path),
        "index": {"added": 0},
    }
    clean_events: list[dict] = []
    try:
        for raw in raw_events:
            clean = _sanitize(raw)
            if clean is None:
                report["skipped_invalid"] += 1
                continue
            prov = _provenance(clean)
            store.record(TrackEvent(**clean), provenance=prov)
            clean_events.append(clean)
            report["ingested"] += 1
            report["provenance"][prov] = report["provenance"].get(prov, 0) + 1
            report["per_cam"][clean["cam_id"]] = report["per_cam"].get(clean["cam_id"], 0) + 1
            cluster = (clusters.get(clean["cam_id"]) or {}).get("cluster") or "unknown"
            report["per_cluster"][cluster] = report["per_cluster"].get(cluster, 0) + 1
        report["db_total"] = store.count()
    finally:
        store.close()

    report["cross_cam_top"] = _cross_cam_pairs(clean_events)
    if embed_index:
        report["index"] = _append_to_search_index(
            raw_events,
            # one index item per (cam, track): first clean event for the track
            list({(c["cam_id"], c["track_id"]): c for c in clean_events}.values()),
            Path(index_path),
            embedder_factory=embedder_factory,
        )
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Ingest a GPU burst result into the live stores.")
    ap.add_argument("--events", default=str(DEFAULT_EVENTS))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--index", default=str(DEFAULT_INDEX))
    ap.add_argument("--skip-index", action="store_true", help="skip archive search-index append")
    args = ap.parse_args()
    report = ingest_events(
        args.events,
        db_path=args.db,
        index_path=args.index,
        embed_index=not args.skip_index,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
