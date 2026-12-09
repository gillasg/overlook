#!/usr/bin/env python3
"""Remote Colab worker for one explicit GPU burst (see pipeline/gpu_burst.py).

Executed remotely by ``colab-acct <account> exec -f`` after the repo tarball
is uploaded to ``/content/overlook.tgz``. It extracts the tarball, installs
the GPU extras, then runs the four-model pipeline (YOLO26-Pose + SigLIP 2
NaFlex + DINO + event-gated Qwen3-VL) over verified sample frames from the
Tokyo Shinjuku/Shibuya corridors and the Times Square NYC DOT camera.

Outputs (written incrementally per camera so a killed client still leaves
honest partial results on the VM):
  /content/overlook/data/gpu_burst/events-<cam>.json
  /content/overlook/data/gpu_burst/events.json
  /content/overlook/data/gpu_burst/summary.json

Refuses to run on CPU unless OVERLOOK_BURST_ALLOW_CPU=1: CPU-smoke output
must never be presented as a GPU measurement. Configuration comes from
environment variables set by the runner (OVERLOOK_BURST_CAMS,
OVERLOOK_BURST_MAX_FRAMES, OVERLOOK_BURST_SKIP_QWEN).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/content/overlook")
TARBALL = Path("/content/overlook.tgz")
OUT_DIR = ROOT / "data" / "gpu_burst"
PROOF_QUERIES = ("person walking", "walking pedestrian", "vehicle on road", "person in street")


def run(cmd, **kwargs):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kwargs)


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def load_frames(cam_id: str, max_frames: int) -> tuple[list, dict]:
    cam_dir = ROOT / "data" / "samples" / cam_id
    paths = sorted(cam_dir.glob("*.jpg"))
    meta: dict = {}
    meta_path = cam_dir / "meta.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
        except Exception:  # noqa: BLE001
            meta = {}
    frames = []
    import cv2

    for path in paths[:max_frames]:
        img = cv2.imread(str(path))
        if img is not None:
            frames.append((path.name, img))
    return frames, meta


def main() -> int:
    started = time.time()
    if TARBALL.exists():
        ROOT.mkdir(parents=True, exist_ok=True)
        run(["tar", "xzf", str(TARBALL), "-C", str(ROOT)])
    if not (ROOT / "config" / "clusters.json").exists():
        print("ERROR: extracted repo not found at", ROOT, flush=True)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT))

    cams = [c.strip() for c in os.environ.get("OVERLOOK_BURST_CAMS", "").split(",") if c.strip()]
    if not cams:
        from pipeline.gpu_burst import DEFAULT_CAMS

        cams = list(DEFAULT_CAMS)
    max_frames = int(os.environ.get("OVERLOOK_BURST_MAX_FRAMES", "3") or 3)
    skip_qwen = _env_bool("OVERLOOK_BURST_SKIP_QWEN")
    allow_cpu = _env_bool("OVERLOOK_BURST_ALLOW_CPU")

    run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-q",
            "--no-input",
            "ultralytics",
            "transformers",
            "sentencepiece",
            "lapx",
            "opencv-python-headless<5",
            "httpx[socks]",
        ]
    )

    import torch

    cuda_ok = torch.cuda.is_available()
    gpu_name = torch.cuda.get_device_name(0) if cuda_ok else "cpu"
    print(f"torch={torch.__version__} cuda={cuda_ok} gpu={gpu_name}", flush=True)
    if not cuda_ok and not allow_cpu:
        (OUT_DIR / "summary.json").write_text(
            json.dumps(
                {
                    "error": "CUDA unavailable; refusing to fabricate GPU results",
                    "device": "cpu",
                    "gpu": gpu_name,
                    "cams": cams,
                },
                indent=2,
            )
            + "\n"
        )
        print("ERROR: CUDA unavailable and --allow-cpu not set; refusing.", flush=True)
        return 3
    device = "cuda" if cuda_ok else "cpu"

    from pipeline.four_model import FourModelPipeline, PipelineConfig, PoseByteTracker, search_events
    from pipeline.text_search import describe_attributes
    from pipeline.track_events import TrackEventStream, cosine

    config = PipelineConfig(
        device=device,
        imgsz=960,
        conf=0.25,
        qwen_4bit=not skip_qwen,
    )
    stream = TrackEventStream()
    pipeline = FourModelPipeline(config, stream=stream)
    if skip_qwen:
        pipeline.qwen.ensure_loaded = lambda: False  # type: ignore[method-assign]
    else:
        pipeline.qwen.ensure_loaded()

    all_events: list[dict] = []
    per_cam: dict[str, dict] = {}
    for cam_id in cams:
        frames, meta = load_frames(cam_id, max_frames)
        if not frames:
            per_cam[cam_id] = {"error": "no frames found", "frames": 0, "events": 0}
            print(f"[{cam_id}] no frames, skipping", flush=True)
            continue
        # Fresh tracker per camera so ByteTrack state never crosses cameras;
        # the shared stream/model weights stay loaded.
        pipeline.tracker = PoseByteTracker(
            weights=config.yolo_weights, device=device, imgsz=config.imgsz, conf=config.conf
        )
        ts0 = float(meta.get("captured_at") or time.time())
        cam_events: list[dict] = []
        for idx, (fname, frame) in enumerate(frames):
            evs = pipeline.process_frame(frame, cam_id=cam_id, ts=ts0 + idx)
            for ev in evs:
                rec = ev.to_dict()
                rec["frame_file"] = fname
                if ev.siglip_vec is not None:
                    try:
                        rec["attrs"] = describe_attributes(pipeline._crop(frame, ev.bbox))
                    except Exception:  # noqa: BLE001 - attrs are best-effort
                        rec["attrs"] = {}
                cam_events.append(rec)
        all_events.extend(cam_events)
        (OUT_DIR / f"events-{cam_id}.json").write_text(
            json.dumps(cam_events, indent=1) + "\n"
        )
        tracks = {e["track_id"] for e in cam_events}
        per_cam[cam_id] = {
            "frames": len(frames),
            "events": len(cam_events),
            "tracks": len(tracks),
            "with_siglip": sum(1 for e in cam_events if e.get("siglip_vec")),
            "with_dino": sum(1 for e in cam_events if e.get("dino_vec")),
            "with_pose": sum(1 for e in cam_events if e.get("pose")),
            "with_vlm": sum(1 for e in cam_events if e.get("vlm_note")),
        }
        print(f"[{cam_id}] {per_cam[cam_id]}", flush=True)
        # Incremental flush: partial real results survive a client disconnect.
        (OUT_DIR / "events.json").write_text(json.dumps(all_events, indent=1) + "\n")
        (OUT_DIR / "summary.json").write_text(
            json.dumps(
                {"partial": True, "per_cam": per_cam, "elapsed_s": round(time.time() - started, 1)},
                indent=2,
            )
            + "\n"
        )

    searches: dict[str, object] = {}
    if pipeline.siglip is not None:
        for query in PROOF_QUERIES:
            try:
                searches[query] = search_events(stream, pipeline.siglip, query, k=5)
            except Exception as exc:  # noqa: BLE001
                searches[query] = {"error": str(exc)[:300]}
    else:
        searches = {"error": "siglip embedder unavailable"}

    # Cross-camera appearance handoff candidates: DINO cosine across cameras.
    first_by_track: dict[tuple[str, int], dict] = {}
    for rec in all_events:
        first_by_track.setdefault((rec["cam_id"], rec["track_id"]), rec)
    uniq = [e for e in first_by_track.values() if e.get("dino_vec")]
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

    result = pipeline.result()
    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "device": device,
        "gpu": gpu_name,
        "torch": torch.__version__,
        "elapsed_s": round(time.time() - started, 1),
        "resolved": result.resolved,
        "counts": result.counts,
        "per_cam": per_cam,
        "skipped_qwen": skip_qwen,
        "searches": searches,
        "reid_cross_cam_top": pairs[:10],
        "vlm_notes_sample": [e["vlm_note"] for e in all_events if e.get("vlm_note")][:5],
    }
    (OUT_DIR / "events.json").write_text(json.dumps(all_events, indent=1) + "\n")
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: summary[k] for k in ("resolved", "counts", "per_cam")}, indent=2), flush=True)
    print("GPU_BURST_DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
