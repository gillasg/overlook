#!/usr/bin/env python3
"""Live GPU benchmark for the upgraded 4-model pretrained pipeline.

Runs on a Colab GPU by ``colab-acct <account> exec -f`` after the repo tarball
is uploaded to ``/content/overlook``, and also runs locally for CPU smoke
checks with ``--allow-cpu``.

    python scripts/colab_overlook_l4.py --frames data/samples/ts-dot-053e8995 \
        --out reports/pipeline-4model-run1.json --gpu-name auto

Writes a JSON result next to the markdown report and prints a timing table.
Stage 3 (Qwen3-VL) is event-gated: it fires once per track on first sighting
in this benchmark so real latency + JSON output are captured without paying
VLM cost on every frame.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402


def load_frames(frame_dir: Path, max_frames: int) -> list[np.ndarray]:
    paths = sorted(frame_dir.glob("*.jpg")) or [frame_dir / "still.jpg"]
    frames = []
    for path in paths[:max_frames]:
        img = cv2.imread(str(path))
        if img is not None:
            frames.append(img)
    return frames


def main() -> int:
    ap = argparse.ArgumentParser(description="Overlook 4-model live GPU benchmark.")
    ap.add_argument("--frames", default=str(ROOT / "data" / "samples" / "ts-dot-053e8995"))
    ap.add_argument("--cam-id", default="ts-dot-053e8995")
    ap.add_argument("--max-frames", type=int, default=8)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--imgsz", type=int, default=960)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--yolo-weights", default=None, help="force a YOLO pose checkpoint id/path")
    ap.add_argument("--qwen-model", default=None, help="force a Qwen checkpoint id")
    ap.add_argument("--qwen-4bit", action="store_true", default=True)
    ap.add_argument("--skip-qwen", action="store_true")
    ap.add_argument("--allow-cpu", action="store_true", help="permit CPU when CUDA is absent")
    ap.add_argument("--out", default=str(ROOT / "reports" / "pipeline-4model-run1.json"))
    ap.add_argument("--skip-probe", action="store_true", help="skip HF availability probe")
    args = ap.parse_args()

    import torch

    device = args.device
    cuda_ok = torch.cuda.is_available()
    if not cuda_ok and not args.allow_cpu:
        print("ERROR: CUDA unavailable and --allow-cpu not passed; refusing to benchmark.", flush=True)
        return 2
    if not cuda_ok:
        device = "cpu"
        print("WARNING: CUDA unavailable; benchmarking on CPU (smoke check only).", flush=True)

    gpu_name = torch.cuda.get_device_name(0) if cuda_ok else "cpu"
    print(f"device={device} gpu={gpu_name} torch={torch.__version__}", flush=True)

    from pipeline.four_model import (
        DINO_CANDIDATES,
        QWEN_CANDIDATES,
        SIGLIP2_CANDIDATES,
        FourModelPipeline,
        PipelineConfig,
        check_hf_availability,
        search_events,
    )
    from pipeline.track_events import TrackEventStream

    probe: dict = {}
    if not args.skip_probe:
        print("probing HF availability...", flush=True)
        probe = check_hf_availability(SIGLIP2_CANDIDATES + DINO_CANDIDATES + QWEN_CANDIDATES)
        for model_id, info in probe.items():
            print(f"  HF {model_id}: exists={info['exists']} gated={info['gated']}", flush=True)

    frames = load_frames(Path(args.frames), args.max_frames)
    if not frames:
        print(f"ERROR: no frames found under {args.frames}", flush=True)
        return 2
    print(f"loaded {len(frames)} frame(s) from {args.frames}", flush=True)

    config = PipelineConfig(
        device=device,
        imgsz=args.imgsz,
        conf=args.conf,
        yolo_weights=args.yolo_weights,
        qwen_model=args.qwen_model,
        qwen_4bit=bool(args.qwen_4bit and not args.skip_qwen),
    )
    stream = TrackEventStream()
    started = time.time()
    pipeline = FourModelPipeline(config, stream=stream)
    if args.skip_qwen:
        # Never load Qwen; summarize() would lazy-load on first fire.
        pipeline.qwen.ensure_loaded = lambda: False  # type: ignore[method-assign]
    else:
        # Load Stage 3 outside the per-frame timing loop so the reported
        # stage-3 latency is pure generation, not checkpoint load.
        pipeline.qwen.ensure_loaded()
    result = pipeline.process_frames(frames, cam_id=args.cam_id, fps=1.0)
    elapsed = round(time.time() - started, 2)

    # Plain-English search demo over the emitted stream.
    searches: dict[str, list] = {}
    try:
        for query in ("person in street", "vehicle on road", "walking pedestrian"):
            searches[query] = search_events(stream, pipeline.siglip, query, k=5)
    except Exception as exc:  # noqa: BLE001
        searches["error"] = [str(exc)[:300]]

    # Cross-camera ReID demo: cosine between DINO vectors of distinct tracks.
    reid_pairs = []
    events = result.events
    seen: dict[tuple[str, int], object] = {}
    for ev in events:
        seen.setdefault((ev.cam_id, ev.track_id), ev)
    uniq = list(seen.values())
    for i in range(len(uniq)):
        for j in range(i + 1, len(uniq)):
            a, b = uniq[i], uniq[j]
            from pipeline.track_events import cosine

            sim = cosine(a.dino_vec, b.dino_vec)
            sig = cosine(a.siglip_vec, b.siglip_vec)
            reid_pairs.append(
                {
                    "a": f"{a.cam_id}:{a.track_id}",
                    "b": f"{b.cam_id}:{b.track_id}",
                    "dino_cosine": round(sim, 4),
                    "siglip_cosine": round(sig, 4),
                }
            )
    reid_pairs.sort(key=lambda row: row["dino_cosine"], reverse=True)

    vlm_notes = [ev.vlm_note for ev in events if ev.vlm_note is not None]
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "device": device,
        "gpu": gpu_name,
        "torch": torch.__version__,
        "frames": len(frames),
        "elapsed_s": elapsed,
        "resolved": result.resolved,
        "timings_ms_mean": result.timings_ms,
        "fps_like": {k: round(v, 2) for k, v in result.fps_like.items()},
        "counts": result.counts,
        "hf_probe": probe,
        "searches": searches,
        "reid_top_pairs": reid_pairs[:10],
        "vlm_notes_sample": vlm_notes[:3],
        "events_sample": [ev.to_dict() for ev in events[:10]],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(json.dumps({k: payload[k] for k in ("resolved", "timings_ms_mean", "fps_like", "counts")}, indent=2))
    print(f"wrote {out} in {elapsed}s", flush=True)
    print("BENCHMARK_DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
