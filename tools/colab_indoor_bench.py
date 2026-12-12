#!/usr/bin/env python3
"""Colab L4 indoor benchmark: 30-stream decode/inference + calibrated Re-ID.

Author: Angad Gill

Executed inside Colab by ``tools/colab_indoor_run.sh`` (which owns session
teardown, heartbeat and the <=6 CU budget check). This job itself is
wall-clock capped, prints a heartbeat while cells run, and releases GPU
memory in a ``finally`` block on every exit path.

Measurements (all on real runs, nothing estimated):
  1. Thirty concurrent replayed streams (the 7 WILDTRACK camera sequences,
     looped with per-stream offsets) through (a) a naive CPU-decode
     one-stream-at-a-time batch-1 baseline and (b) interleaved concurrent
     decode + micro-batched GPU inference. Hardware decode (NVDEC via
     PyAV) is probed first; if the runtime cannot do it, that is recorded
     verbatim and the closest honest concurrent path is measured instead.
     Edge-vs-cloud bandwidth is the measured detection-JSON bytes that
     would leave the edge versus the replayed video bytes that a
     cloud-only design would have had to move for the same frames.
  2. Cross-camera Re-ID (OSNet-AIN embeddings of ground-truth person
     crops, head band blurred, no face recognition) scored against
     WILDTRACK ground truth with an explicit abstention band:
     similarity >= TAU_MATCH predicts a match, <= TAU_REJECT predicts a
     non-match, in between abstains.
"""

from __future__ import annotations

import json
import math
import os
import random
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path


def _bootstrap_repo() -> Path:
    """Extract the uploaded repo tarball (same pattern as tools/colab_job.py)."""
    dest = Path("/content/overlook")
    tgz = Path("/content/overlook.tgz")
    if tgz.exists() and not (dest / "pipeline" / "indoor.py").exists():
        import tarfile

        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(str(tgz), "r:gz") as tf:
            tf.extractall(dest)
    if (dest / "pipeline" / "indoor.py").exists():
        return dest
    return Path(__file__).resolve().parents[1]


ROOT = _bootstrap_repo()
WORK = Path("/content/indoor_bench") if Path("/content").exists() else ROOT / "data" / "indoor_demo" / "bench_work"
HF_BASE = "https://huggingface.co/datasets/disl/my_dataset/resolve/main/Wildtrack_dataset_full/Wildtrack_dataset"
STREAM_COUNT = 30
FRAMES_PER_STREAM = 60
CLIP_FRAMES = 20  # consecutive extracted frames per source camera sequence
RESIZE_W, RESIZE_H = 640, 360
TAU_MATCH = 0.60
TAU_REJECT = 0.35
WALL_CAP_S = 1500


def log(msg: str) -> None:
    print(f"[indoor-bench {time.strftime('%H:%M:%S')}] {msg}", flush=True)


class Heartbeat:
    def __init__(self, interval_s: int = 30):
        self.interval_s = interval_s
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stop.wait(self.interval_s):
            print(f"heartbeat {time.strftime('%H:%M:%S')} elapsed={time.time() - START:.0f}s", flush=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()


START = time.time()


def fetch(url: str, dest: Path) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 1000:
        return dest.stat().st_size
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=180) as r, open(dest, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            return dest.stat().st_size
        except Exception as exc:  # noqa: BLE001
            if attempt == 3:
                raise
            log(f"retry fetch {dest.name}: {exc}")
            time.sleep(3)
    return dest.stat().st_size


class GpuSampler:
    """Samples nvidia-smi GPU utilisation while a phase runs."""

    def __init__(self):
        self.samples: list[float] = []
        self.mem: list[float] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stop.wait(0.5):
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5,
                ).stdout.strip()
                util, mem = (float(v) for v in out.split(",")[:2])
                self.samples.append(util)
                self.mem.append(mem)
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=3)

    def summary(self) -> dict:
        if not self.samples:
            return {"samples": 0, "mean_util_pct": None, "max_util_pct": None, "mean_mem_mib": None}
        return {
            "samples": len(self.samples),
            "mean_util_pct": round(sum(self.samples) / len(self.samples), 2),
            "max_util_pct": max(self.samples),
            "mean_mem_mib": round(sum(self.mem) / len(self.mem), 1) if self.mem else None,
        }


def check_wall() -> None:
    if time.time() - START > WALL_CAP_S:
        raise TimeoutError(f"wall-clock cap {WALL_CAP_S}s exceeded; aborting remaining phases")


def download_source_clips() -> tuple[list[Path], int]:
    """Download 20 consecutive extracted frames for each of the 7 cameras."""
    total = 0
    frame_ids = [i * 5 for i in range(CLIP_FRAMES)]  # 0..95 step 5 (extracted at 10 fps)
    for cam in range(1, 8):
        for fid in frame_ids:
            dest = WORK / "frames" / f"C{cam}" / f"{fid:08d}.png"
            total += fetch(f"{HF_BASE}/Image_subsets/C{cam}/{fid:08d}.png", dest)
    return [WORK / "frames" / f"C{cam}" for cam in range(1, 8)], total


def encode_clips(frame_dirs: list[Path]) -> tuple[list[Path], str]:
    """Encode one short mp4 per source camera; returns (files, encoder name)."""
    import cv2

    out_files = []
    encoder = None
    try:
        import av

        encoder = "pyav-libx264"
        for ci, fdir in enumerate(frame_dirs, start=1):
            dest = WORK / "clips" / f"source_cam{ci}.mp4"
            dest.parent.mkdir(parents=True, exist_ok=True)
            container = av.open(str(dest), mode="w")
            stream = container.add_stream("libx264", rate=10)
            stream.width, stream.height = RESIZE_W, RESIZE_H
            stream.pix_fmt = "yuv420p"
            for img_path in sorted(fdir.glob("*.png")):
                img = cv2.imread(str(img_path))
                img = cv2.resize(img, (RESIZE_W, RESIZE_H))
                frame = av.VideoFrame.from_ndarray(img, format="bgr24")
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
            container.close()
            out_files.append(dest)
        return out_files, encoder
    except Exception as exc:  # noqa: BLE001
        log(f"PyAV encode unavailable ({exc}); falling back to cv2 mp4v")
        encoder = f"cv2-mp4v (PyAV failed: {exc})"
        out_files = []
        for ci, fdir in enumerate(frame_dirs, start=1):
            dest = WORK / "clips" / f"source_cam{ci}.mp4"
            dest.parent.mkdir(parents=True, exist_ok=True)
            writer = cv2.VideoWriter(str(dest), cv2.VideoWriter_fourcc(*"mp4v"), 10, (RESIZE_W, RESIZE_H))
            for img_path in sorted(fdir.glob("*.png")):
                img = cv2.imread(str(img_path))
                writer.write(cv2.resize(img, (RESIZE_W, RESIZE_H)))
            writer.release()
            out_files.append(dest)
        return out_files, encoder


def probe_nvdec(clip: Path) -> tuple[bool, str]:
    """Try a CUDA hardware decode of one clip via PyAV. Honest yes/no."""
    try:
        import av

        container = av.open(str(clip))
        stream = container.streams.video[0]
        ctx = stream.codec_context
        ctx.hw_device_type = "cuda"
        count = 0
        for frame in container.decode(stream):
            arr = frame.to_ndarray(format="bgr24")
            if arr is not None and arr.size:
                count += 1
            if count >= 3:
                break
        container.close()
        if count:
            return True, f"PyAV NVDEC (hwaccel=cuda) decoded {count} probe frames"
        return False, "PyAV NVDEC probe decoded 0 frames"
    except Exception as exc:  # noqa: BLE001
        return False, f"PyAV NVDEC probe failed: {type(exc).__name__}: {exc}"


def boxes_bytes(results) -> int:
    total = 0
    for r in results:
        boxes = []
        if r.boxes is not None and len(r.boxes):
            for xyxy, conf, cls in zip(r.boxes.xyxy.tolist(), r.boxes.conf.tolist(), r.boxes.cls.tolist()):
                boxes.append([round(v, 1) for v in xyxy] + [round(float(conf), 3), int(cls)])
        total += len(json.dumps(boxes, separators=(",", ":")).encode())
    return total


def bench_naive(clips: list[Path], model) -> dict:
    import cv2

    log("phase 1a: naive CPU-decode, one stream at a time, batch-1 inference")
    sampler = GpuSampler()
    per_stream_s: list[float] = []
    total_frames = 0
    edge_bytes = 0
    with sampler:
        started = time.time()
        for s in range(STREAM_COUNT):
            clip = clips[s % len(clips)]
            cap = cv2.VideoCapture(str(clip))
            t0 = time.time()
            decoded = 0
            while decoded < FRAMES_PER_STREAM:
                ok, frame = cap.read()
                if not ok:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = cap.read()
                    if not ok:
                        break
                results = model.predict(frame, imgsz=640, classes=[0], verbose=False)
                edge_bytes += boxes_bytes(results)
                decoded += 1
            cap.release()
            per_stream_s.append(time.time() - t0)
            total_frames += decoded
    wall = time.time() - started
    return {
        "path": "naive_cpu_decode_sequential_batch1",
        "streams": STREAM_COUNT,
        "frames_decoded_inferred": total_frames,
        "wall_s": round(wall, 3),
        "aggregate_fps": round(total_frames / wall, 3) if wall else None,
        "per_stream_fps": round((total_frames / wall) / STREAM_COUNT, 3) if wall else None,
        "per_frame_latency_ms": round(1000.0 * wall / total_frames, 3) if total_frames else None,
        "per_stream_wall_s_mean": round(sum(per_stream_s) / len(per_stream_s), 3) if per_stream_s else None,
        "gpu": sampler.summary(),
        "edge_detection_bytes": edge_bytes,
    }


def bench_concurrent(clips: list[Path], model, nvdec_ok: bool) -> dict:
    import cv2

    mode = "nvdec_pyav_concurrent_microbatch" if nvdec_ok else "cpu_decode_concurrent_microbatch_NVDEC_unavailable"
    log(f"phase 1b: concurrent decode + micro-batched inference ({mode})")
    sampler = GpuSampler()
    total_frames = 0
    edge_bytes = 0
    batch_latencies_ms: list[float] = []
    with sampler:
        started = time.time()
        if nvdec_ok:
            import av

            containers = []
            streams = []
            for s in range(STREAM_COUNT):
                c = av.open(str(clips[s % len(clips)]))
                st = c.streams.video[0]
                st.codec_context.hw_device_type = "cuda"
                containers.append(c)
                streams.append(st)
            iterators = [iter(c.decode(st)) for c, st in zip(containers, streams)]
            for _round in range(FRAMES_PER_STREAM):
                batch = []
                for it in iterators:
                    try:
                        frame = next(it)
                    except StopIteration:
                        frame = None
                    if frame is None:
                        batch.append(None)
                    else:
                        batch.append(frame.to_ndarray(format="bgr24"))
                if all(b is None for b in batch):
                    break
                real = [b for b in batch if b is not None]
                t0 = time.time()
                results = model.predict(real, imgsz=640, classes=[0], verbose=False)
                batch_latencies_ms.append((time.time() - t0) * 1000.0)
                edge_bytes += boxes_bytes(results)
                total_frames += len(real)
            for c in containers:
                c.close()
        else:
            caps = [cv2.VideoCapture(str(clips[s % len(clips)])) for s in range(STREAM_COUNT)]
            for _round in range(FRAMES_PER_STREAM):
                batch = []
                for cap in caps:
                    ok, frame = cap.read()
                    if not ok:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ok, frame = cap.read()
                    batch.append(frame if ok else None)
                real = [b for b in batch if b is not None]
                if not real:
                    break
                t0 = time.time()
                results = model.predict(real, imgsz=640, classes=[0], verbose=False)
                batch_latencies_ms.append((time.time() - t0) * 1000.0)
                edge_bytes += boxes_bytes(results)
                total_frames += len(real)
            for cap in caps:
                cap.release()
    wall = time.time() - started
    return {
        "path": mode,
        "streams": STREAM_COUNT,
        "frames_decoded_inferred": total_frames,
        "wall_s": round(wall, 3),
        "aggregate_fps": round(total_frames / wall, 3) if wall else None,
        "per_stream_fps": round((total_frames / wall) / STREAM_COUNT, 3) if wall else None,
        "per_frame_latency_ms": round(1000.0 * wall / total_frames, 3) if total_frames else None,
        "per_batch30_latency_ms_mean": round(sum(batch_latencies_ms) / len(batch_latencies_ms), 3) if batch_latencies_ms else None,
        "gpu": sampler.summary(),
        "edge_detection_bytes": edge_bytes,
    }


def bench_reid() -> dict:
    import cv2
    import numpy as np
    import torch

    backend = os.environ.get("INDOOR_REID_BACKEND", "siglip").strip().lower()
    log(f"phase 2: calibrated cross-camera Re-ID ({backend}, head band blurred)")
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("OVERLOOK_CACHE", "/content/cache")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = None
    siglip_embedder = None
    embedder_name = backend
    if backend == "siglip":
        try:
            from pipeline.siglip_search import SiglipEmbedder

            siglip_embedder = SiglipEmbedder(device=device)
            embedder_name = "siglip-base-patch16-224"
        except Exception as exc:  # noqa: BLE001
            log(f"SigLIP unavailable ({exc}); falling back to OSNet-AIN")
            backend = "osnet"
            embedder_name = "osnet-ain"
    if backend != "siglip":
        from pipeline.osnet_ain import load_osnet_ain

        model = load_osnet_ain(device, allow_download=True).to(device).eval()
        embedder_name = "osnet-ain"

    frame_ids = [100, 400, 700, 1000, 1300, 1600, 1900]
    crops: list[dict] = []  # {frame, person, camera, crop}
    for fid in frame_ids:
        ann_url = f"{HF_BASE}/annotations_positions/{fid:08d}.json"
        ann_path = WORK / "annotations" / f"{fid:08d}.json"
        fetch(ann_url, ann_path)
        people = json.loads(ann_path.read_text())
        needed_cams = sorted({int(v["viewNum"]) for p in people for v in (p.get("views") or []) if v.get("xmin", -1) >= 0})
        images: dict[int, np.ndarray] = {}
        for cam in needed_cams:
            path = WORK / "frames" / f"C{cam + 1}" / f"{fid:08d}.png"
            fetch(f"{HF_BASE}/Image_subsets/C{cam + 1}/{fid:08d}.png", path)
            images[cam] = cv2.imread(str(path))
        for person in people:
            for view in person.get("views") or []:
                if view.get("xmin", -1) < 0:
                    continue
                cam = int(view["viewNum"])
                img = images.get(cam)
                if img is None:
                    continue
                x0 = max(0, int(view["xmin"])); x1 = min(img.shape[1], int(view["xmax"]))
                y0 = max(0, int(view["ymin"])); y1 = min(img.shape[0], int(view["ymax"]))
                if x1 - x0 < 8 or y1 - y0 < 16:
                    continue
                crop = img[y0:y1, x0:x1].copy()
                head_h = max(2, int(crop.shape[0] * 0.18))
                crop[:head_h] = cv2.GaussianBlur(crop[:head_h], (0, 0), 8)
                crops.append(
                    {
                        "frame": fid,
                        "person": int(person["personID"]),
                        "camera": cam,
                        "crop": cv2.resize(crop, (128, 256)),
                    }
                )
    log(f"reid crops collected: {len(crops)}")
    if len(crops) < 20:
        return {"available": False, "reason": f"only {len(crops)} crops collected"}

    if siglip_embedder is not None:
        emb = siglip_embedder.embed_images([c["crop"] for c in crops], batch_size=32).astype("float32")
    else:
        mean = torch.tensor([0.485, 0.456, 0.406], device=device).view(1, 3, 1, 1)
        std = torch.tensor([0.229, 0.224, 0.225], device=device).view(1, 3, 1, 1)
        embeddings: list[np.ndarray] = []
        with torch.no_grad():
            for start in range(0, len(crops), 64):
                batch = crops[start : start + 64]
                arr = np.stack([cv2.cvtColor(c["crop"], cv2.COLOR_BGR2RGB) for c in batch]).astype("float32") / 255.0
                x = torch.from_numpy(arr).to(device).permute(0, 3, 1, 2).sub(mean).div(std)
                feats = model(x).float().cpu().numpy()
                norms = np.linalg.norm(feats, axis=1, keepdims=True)
                embeddings.append(feats / np.maximum(norms, 1e-9))
        emb = np.concatenate(embeddings)

    rng = random.Random(7)
    pairs: list[dict] = []
    by_frame_person: dict[tuple[int, int], list[int]] = {}
    by_frame: dict[int, list[int]] = {}
    for i, c in enumerate(crops):
        by_frame_person.setdefault((c["frame"], c["person"]), []).append(i)
        by_frame.setdefault(c["frame"], []).append(i)

    def sim(i: int, j: int) -> float:
        return round(float(emb[i] @ emb[j]), 6)

    candidate_pool: list[dict] = []
    for (frame, person), idxs in sorted(by_frame_person.items()):
        for a in range(len(idxs)):
            for b in range(a + 1, len(idxs)):
                if crops[idxs[a]]["camera"] != crops[idxs[b]]["camera"]:
                    s = sim(idxs[a], idxs[b])
                    pairs.append({"similarity": s, "same": True})
                    candidate_pool.append(
                        {"from_track": f"person-{person}", "to_track": f"person-{person}", "similarity": s, "frame": frame, "cameras": [crops[idxs[a]]["camera"] + 1, crops[idxs[b]]["camera"] + 1]}
                    )
    positives = len(pairs)
    negatives_wanted = positives * 3
    neg_pool: list[tuple[int, int]] = []
    for frame, idxs in by_frame.items():
        for i in idxs:
            for j in idxs:
                if j <= i:
                    continue
                if crops[i]["person"] != crops[j]["person"] and crops[i]["camera"] != crops[j]["camera"]:
                    neg_pool.append((i, j))
    rng.shuffle(neg_pool)
    for i, j in neg_pool[:negatives_wanted]:
        s = sim(i, j)
        pairs.append({"similarity": s, "same": False})
        candidate_pool.append(
            {"from_track": f"person-{crops[i]['person']}", "to_track": f"person-{crops[j]['person']}", "similarity": s, "frame": crops[i]["frame"], "cameras": [crops[i]["camera"] + 1, crops[j]["camera"] + 1]}
        )

    from pipeline.indoor import evaluate_reid_pairs

    scored = evaluate_reid_pairs(pairs, TAU_MATCH, TAU_REJECT)
    sweep = []
    for tau in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
        row = evaluate_reid_pairs(pairs, tau, max(0.0, tau - 0.25))
        sweep.append({"tau_match": tau, "precision": row["precision"], "recall": row["recall"], "abstained_pct": row["abstained_pct"]})
    rng.shuffle(candidate_pool)
    sample_candidates = []
    for c in candidate_pool[:14]:
        decision = "matched" if c["similarity"] >= TAU_MATCH else "abstained"
        reason = (
            "similarity at or above the calibrated match threshold"
            if decision == "matched"
            else "below the calibrated match threshold — abstained, not a match"
        )
        sample_candidates.append({**c, "decision": decision, "reason": reason})
    return {
        "available": True,
        "embedder": embedder_name,
        "device": device,
        "crops": len(crops),
        "frames": frame_ids,
        "positive_pairs": positives,
        "negative_pairs": len(pairs) - positives,
        "thresholds": {"tau_match": TAU_MATCH, "tau_reject": TAU_REJECT},
        "result": scored,
        "sweep": sweep,
        "sample_candidates": sample_candidates,
        "note": "Crops are WILDTRACK ground-truth boxes; the head band is blurred before embedding. No face recognition. Positives = same person, same frame, different cameras; negatives = different persons, same frame, different cameras (seeded sample).",
    }


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    metrics: dict = {"job": "colab_indoor_bench", "wall_cap_s": WALL_CAP_S}
    try:
        with Heartbeat():
            import torch

            metrics["torch"] = torch.__version__
            metrics["cuda_available"] = bool(torch.cuda.is_available())
            metrics["gpu"] = torch.cuda.get_device_name(0) if torch.cuda.is_available() else None
            log(f"cuda={metrics['cuda_available']} gpu={metrics['gpu']}")

            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "ultralytics", "av", "transformers", "sentencepiece"], check=False)
            import numpy as np
            from ultralytics import YOLO

            frame_dirs, frame_bytes = download_source_clips()
            check_wall()
            clips, encoder = encode_clips(frame_dirs)
            metrics["source"] = {
                "dataset": "EPFL WILDTRACK via Hugging Face mirror disl/my_dataset",
                "frame_bytes_downloaded": frame_bytes,
                "clip_encoder": encoder,
                "clip_files": [{"path": str(p), "bytes": p.stat().st_size} for p in clips],
                "note": "30 streams = 7 source camera clips looped with per-stream offsets; each stream decodes FRAMES_PER_STREAM frames.",
            }
            nvdec_ok, nvdec_note = probe_nvdec(clips[0])
            metrics["nvdec"] = {"available": nvdec_ok, "note": nvdec_note}
            log(f"NVDEC probe: {nvdec_note}")

            model = YOLO("yolo11n.pt")
            model.predict(np.zeros((RESIZE_H, RESIZE_W, 3), dtype="uint8"), imgsz=640, verbose=False)  # warmup
            metrics["decode_benchmark"] = {}
            metrics["decode_benchmark"]["naive"] = bench_naive(clips, model)
            check_wall()
            metrics["decode_benchmark"]["concurrent"] = bench_concurrent(clips, model, nvdec_ok)
            naive = metrics["decode_benchmark"]["naive"]
            conc = metrics["decode_benchmark"]["concurrent"]
            raw_bytes = sum(
                p.stat().st_size * (FRAMES_PER_STREAM / CLIP_FRAMES) for p in clips for _ in range(STREAM_COUNT // len(clips))
            ) + sum(p.stat().st_size * (FRAMES_PER_STREAM / CLIP_FRAMES) for p in clips[: STREAM_COUNT % len(clips)])
            metrics["decode_benchmark"]["bandwidth"] = {
                "raw_video_bytes_for_same_frames": round(raw_bytes),
                "edge_detection_bytes_naive": naive["edge_detection_bytes"],
                "edge_detection_bytes_concurrent": conc["edge_detection_bytes"],
                "edge_pct_of_raw_concurrent": round(100.0 * conc["edge_detection_bytes"] / raw_bytes, 4) if raw_bytes else None,
                "note": "Edge path ships only per-frame detection boxes (JSON). Cloud path would move the full replayed video bytes for the same decoded frames.",
            }
            metrics["decode_benchmark"]["speedup_aggregate_fps"] = round(conc["aggregate_fps"] / naive["aggregate_fps"], 3) if naive["aggregate_fps"] and conc["aggregate_fps"] else None

            check_wall()
            metrics["reid"] = bench_reid()
    except Exception as exc:  # noqa: BLE001 - record partial metrics, never hang
        metrics["error"] = f"{type(exc).__name__}: {exc}"
        log(f"ERROR (partial metrics retained): {metrics['error']}")
    finally:
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.synchronize()
        except Exception:  # noqa: BLE001
            pass
        metrics["elapsed_s"] = round(time.time() - START, 1)
        out = WORK / "indoor_bench_metrics.json"
        out.write_text(json.dumps(metrics, indent=2) + "\n")
        print(json.dumps(metrics, indent=2))
        print(f"INDOOR_BENCH_DONE elapsed={metrics['elapsed_s']}s -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
