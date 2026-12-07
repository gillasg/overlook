#!/usr/bin/env python3
"""Shibuya ground-truth validator.

The operator of the Shibuya Center-gai camera burns a live AI pedestrian count into the
bottom banner of the 1080p frame. This script OCRs that ROI with tesseract and compares
it to our own YOLOv11 person count on the same frame.

    .venv/bin/python tools/shibuya_benchmark.py
    .venv/bin/python tools/shibuya_benchmark.py --all-frames --conf 0.2

Output: data/shibuya_benchmark.json plus a per-frame table.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.detector import YoloByteTracker  # noqa: E402

DEFAULT_CAMERA = "shibuya-center-gai-arch"
PATTERN = r"Current number of pedestrians\s+(\d+)"
# The operator counts the foreground street, not the banner or distant skyline.
COUNT_ROI = (0.02, 0.16, 0.99, 0.78)


def load_camera(camera_id: str) -> dict:
    data = json.loads((ROOT / "config" / "clusters.json").read_text())
    for cluster in data["clusters"].values():
        for cam in cluster["cameras"]:
            if cam["id"] == camera_id:
                return {**cam, "cluster": cluster["id"]}
    raise SystemExit(f"unknown camera {camera_id}")


def ocr_counter(image: np.ndarray, roi_norm: list[float]) -> tuple[int | None, str]:
    if not shutil.which("tesseract"):
        return None, "tesseract not installed"
    h, w = image.shape[:2]
    x1, y1, x2, y2 = [
        int(round(a * b)) for a, b in zip(roi_norm, [w, h, w, h])
    ]
    roi = image[max(0, y1) : min(h, y2), max(0, x1) : min(w, x2)]
    if roi.size == 0:
        return None, "empty ROI"
    roi = cv2.resize(roi, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    tmp = Path(tempfile.mkstemp(suffix=".png")[1])
    cv2.imwrite(str(tmp), gray)
    try:
        proc = subprocess.run(
            ["tesseract", str(tmp), "stdout", "--psm", "6", "-l", "eng"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        text = proc.stdout.strip()
    finally:
        tmp.unlink(missing_ok=True)
    m = re.search(PATTERN, text, re.I)
    if m:
        return int(m.group(1)), text
    # Fallback: the first integer on the "Current number" line.
    for line in text.splitlines():
        if "current number" in line.lower():
            nums = re.findall(r"\d+", line)
            if nums:
                return int(nums[0]), text
    return None, text


def yolo_count(image: np.ndarray, conf: float, imgsz: int, device: str | None, count_roi) -> tuple[int, list]:
    tracker = YoloByteTracker(device=device, imgsz=imgsz, conf=conf)
    dets = tracker.update(image)
    h, w = image.shape[:2]
    x1, y1, x2, y2 = [a * b for a, b in zip(count_roi, [w, h, w, h])]
    kept = []
    for d in dets:
        if d.cls_name != "person":
            continue
        px, py = d.foot
        if x1 <= px <= x2 and y1 <= py <= y2:
            kept.append(d)
    return len(kept), kept


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--camera", default=DEFAULT_CAMERA)
    ap.add_argument("--image", default=None)
    ap.add_argument("--all-frames", action="store_true")
    ap.add_argument("--operator-count", type=int, default=None, help="override OCR value")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--imgsz", type=int, default=1920)
    ap.add_argument("--device", default=None)
    ap.add_argument("--out", default=str(ROOT / "data" / "shibuya_benchmark.json"))
    args = ap.parse_args(argv)

    cam = load_camera(args.camera)
    roi = cam.get("counter_roi", {}).get("normalized_xyxy", [0.33, 0.795, 0.90, 0.975])
    sample_dir = ROOT / "data" / "samples" / cam["id"]
    if args.image:
        images = [Path(args.image)]
    elif args.all_frames:
        images = sorted(sample_dir.glob("frame_*.jpg"))
        if not images:
            images = [sample_dir / "still.jpg"]
    else:
        images = [sample_dir / "still.jpg"]

    print(f"Shibuya benchmark: {cam['id']} ({cam['name']})")
    print(f"  counter ROI (normalized): {roi}")
    print(f"  our count ROI: {list(COUNT_ROI)}  conf={args.conf}  imgsz={args.imgsz}")
    rows = []
    for path in images:
        img = cv2.imread(str(path))
        if img is None:
            print(f"  skip {path} (unreadable)")
            continue
        op, text = (args.operator_count, "override") if args.operator_count is not None else ocr_counter(img, roi)
        yc, dets = yolo_count(img, args.conf, args.imgsz, args.device, COUNT_ROI)
        err = abs(yc - op) if op is not None else None
        rel = (err / op) if (op and err is not None) else None
        rows.append(
            {
                "image": str(path.relative_to(ROOT)),
                "operator_count": op,
                "yolo_count": yc,
                "abs_error": err,
                "relative_error": round(rel, 3) if rel is not None else None,
                "ocr_text": text[:240] if op is None or args.operator_count is None else "override",
            }
        )
        print(
            f"  {path.name:20s} operator={str(op):>4s}  yolo={yc:3d}  "
            f"abs_err={str(err):>4s}  rel={('%.0f%%' % (rel * 100)) if rel is not None else 'n/a'}"
        )

    valid = [r for r in rows if r["operator_count"] is not None]
    summary = {
        "camera_id": cam["id"],
        "frames": len(rows),
        "ocr_frames": len(valid),
        "mean_abs_error": round(float(np.mean([r["abs_error"] for r in valid])), 2) if valid else None,
        "mean_relative_error": round(float(np.mean([r["relative_error"] for r in valid])), 3) if valid else None,
        "rows": rows,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"\nwrote {out}")
    if summary["mean_abs_error"] is not None:
        print(
            f"mean |error| = {summary['mean_abs_error']} people "
            f"({summary['mean_relative_error'] * 100:.0f}% relative) across {len(valid)} OCR frames"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
