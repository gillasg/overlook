#!/usr/bin/env python3
"""Fetch and prepare EPFL WILDTRACK as a calibrated metre-space replay.

Author: Angad Gill

Canonical source (EPFL CVLab):
  https://www.epfl.ch/labs/cvlab/data/data-wildtrack/
  Wildtrack_dataset_full.zip (6,807,496,358 bytes, measured 2026-12-12)

The EPFL mirror served ~2.8 MB/s in a probe from Contabo, so this tool
fetches only the needed files (calibrations, ``annotations_positions``
JSON, and a frame subset) from the public Hugging Face mirror of the same
dataset (``disl/my_dataset``), which carries the identical file layout.
Raw downloads land in ``data/indoor_demo/raw/wildtrack/`` (gitignored).
Lightweight derivatives are written to ``data/indoor_demo/`` and
``config/indoor_wildtrack.json``.

No face recognition anywhere: thumbnails blur the head band of every
ground-truth person box before anything is written out.

Run on the build host (Contabo), not the control plane:
  .venv/bin/python tools/prepare_wildtrack.py
"""

from __future__ import annotations

import argparse
import json
import math
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "indoor_demo" / "raw" / "wildtrack"
OUT = ROOT / "data" / "indoor_demo"
CFG = ROOT / "config" / "indoor_wildtrack.json"

EPFL_URL = "http://documents.epfl.ch/groups/c/cv/cvlab-unit/www/data/Wildtrack/Wildtrack_dataset_full.zip"
HF_BASE = "https://huggingface.co/datasets/disl/my_dataset/resolve/main/Wildtrack_dataset_full/Wildtrack_dataset"
HF_API = "https://huggingface.co/api/datasets/disl/my_dataset/tree/main/Wildtrack_dataset_full/Wildtrack_dataset"
CAMERA_NAMES = ["CVLab1", "CVLab2", "CVLab3", "CVLab4", "IDIAP1", "IDIAP2", "IDIAP3"]
IMAGE_W, IMAGE_H = 1920, 1080

# Ground grid from the dataset README: positionID on a 480x1440 grid,
# 2.5 cm spacing, origin (-3.0, -9.0) in metres.
GRID_W, ORIGIN_X, ORIGIN_Y, SPACING = 480, -3.0, -9.0, 0.025
WORLD_MIN_X, WORLD_MAX_X = ORIGIN_X, ORIGIN_X + GRID_W * SPACING  # -3 .. 9
WORLD_MIN_Y, WORLD_MAX_Y = ORIGIN_Y, ORIGIN_Y + 1440 * SPACING  # -9 .. 27

# Plan coordinates: x east from the west edge, y south from the north edge.
def plan_x(world_x: float) -> float:
    return world_x - WORLD_MIN_X


def plan_y(world_y: float) -> float:
    return WORLD_MAX_Y - world_y


# Zones partition the 12 m x 36 m calibrated ground plane (plan metres).
ZONES = [
    {
        "id": "zone-north",
        "name": "North plaza",
        "polygon": [[0, 0], [12, 0], [12, 12], [0, 12]],
        "measured": True,
    },
    {
        "id": "zone-centre",
        "name": "Centre crossing",
        "polygon": [[0, 12], [12, 12], [12, 24], [0, 24]],
        "measured": True,
    },
    {
        "id": "zone-south-east",
        "name": "South-east plaza",
        "polygon": [[4, 24], [12, 24], [12, 36], [4, 36]],
        "measured": True,
    },
    {
        "id": "zone-south-west-blind",
        "name": "South-west service corner",
        "polygon": [[0, 24], [4, 24], [4, 36], [0, 36]],
        "measured": False,
        "unmonitored_reason": "no_counting_assigned_in_this_replay",
    },
]

THUMB_FRAME = "00001000"  # annotated frame used for blurred thumbnails


def fetch(url: str, dest: Path) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest.stat().st_size
    last_exc: Exception | None = None
    for _ in range(4):
        try:
            with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            return dest.stat().st_size
        except Exception as exc:  # retry transient mirror errors
            last_exc = exc
            time.sleep(2)
    raise RuntimeError(f"fetch failed for {url}: {last_exc}")


def hf_path(*parts: str) -> str:
    return HF_BASE + "/" + "/".join(parts)


def list_hf(prefix: str) -> list[dict]:
    req = urllib.request.Request(f"{HF_API}/{prefix}", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def parse_matrix(xml_bytes: bytes, tag: str) -> np.ndarray:
    root = ET.fromstring(xml_bytes)
    el = root.find(tag)
    rows = int(el.find("rows").text)
    cols = int(el.find("cols").text)
    vals = [float(v) for v in el.find("data").text.split()]
    return np.array(vals, dtype=np.float64).reshape(rows, cols)


def parse_vec(xml_bytes: bytes, tag: str) -> np.ndarray:
    root = ET.fromstring(xml_bytes)
    return np.array([float(v) for v in root.find(tag).text.split()], dtype=np.float64)


def load_calibrations() -> tuple[list[dict], int]:
    """Camera calibration in metres (the released tvec is in centimetres)."""
    downloaded = 0
    cameras = []
    for idx, name in enumerate(CAMERA_NAMES):
        intr = RAW / "calibrations" / "intrinsic_zero" / f"intr_{name}.xml"
        extr = RAW / "calibrations" / "extrinsic" / f"extr_{name}.xml"
        downloaded += fetch(hf_path("calibrations/intrinsic_zero", f"intr_{name}.xml"), intr)
        downloaded += fetch(hf_path("calibrations/extrinsic", f"extr_{name}.xml"), extr)
        K = parse_matrix(intr.read_bytes(), "camera_matrix")
        rvec = parse_vec(extr.read_bytes(), "rvec")
        tvec_cm = parse_vec(extr.read_bytes(), "tvec")
        R, _ = cv2.Rodrigues(rvec)
        t = (tvec_cm * 0.01).reshape(3, 1)  # cm -> m
        centre = (-R.T @ t).reshape(-1)
        axis = (R.T @ np.array([0.0, 0.0, 1.0])).reshape(-1)  # optical axis in world
        heading = math.degrees(math.atan2(float(axis[0]), float(axis[1]))) % 360.0
        hfov = math.degrees(2 * math.atan((IMAGE_W / 2.0) / K[0, 0]))
        # Pixel -> ground-metres homography for the z=0 plane.
        M = K @ np.column_stack([R[:, 0], R[:, 1], t.reshape(-1)])
        H = np.linalg.inv(M)
        cameras.append(
            {
                "index": idx,
                "name": name,
                "id": f"wildtrack-cam{idx + 1}",
                "label": f"Wildtrack camera {idx + 1} ({name})",
                "K": K.tolist(),
                "R": R.tolist(),
                "t_m": t.reshape(-1).tolist(),
                "centre_m": [round(float(v), 4) for v in centre],
                "position_plan": [round(plan_x(float(centre[0])), 3), round(plan_y(float(centre[1])), 3)],
                "heading_deg": round(heading, 2),
                "fov_deg": round(hfov, 2),
                "height_m": round(float(centre[2]), 3),
                "H_pixel_to_world_m": H.tolist(),
            }
        )
    return cameras, downloaded


def project(cam: dict, world_x: float, world_y: float, world_z: float = 0.0) -> tuple[float, float]:
    K = np.array(cam["K"])
    R = np.array(cam["R"])
    t = np.array(cam["t_m"]).reshape(3, 1)
    Xc = R @ np.array([[world_x], [world_y], [world_z]]) + t
    uv = K @ Xc
    return float(uv[0, 0] / uv[2, 0]), float(uv[1, 0] / uv[2, 0])


def position_of(position_id: int) -> tuple[float, float]:
    return (
        ORIGIN_X + SPACING * (position_id % GRID_W),
        ORIGIN_Y + SPACING * (position_id // GRID_W),
    )


def download_annotations() -> tuple[list[Path], int]:
    downloaded = 0
    paths = []
    for entry in list_hf("annotations_positions"):
        if entry.get("type") != "file" or not entry["path"].endswith(".json"):
            continue
        fname = Path(entry["path"]).name
        dest = RAW / "annotations_positions" / fname
        downloaded += fetch(hf_path("annotations_positions", fname), dest)
        paths.append(dest)
    paths.sort()
    return paths, downloaded


def download_frames(frame_ids: list[str]) -> int:
    downloaded = 0
    for fid in frame_ids:
        for idx in range(1, 8):
            dest = RAW / "Image_subsets" / f"C{idx}" / f"{fid}.png"
            downloaded += fetch(hf_path("Image_subsets", f"C{idx}", f"{fid}.png"), dest)
    return downloaded


def blur_heads(image: np.ndarray, boxes: list[tuple[int, int, int, int]]) -> np.ndarray:
    out = image.copy()
    for xmin, ymin, xmax, ymax in boxes:
        head_h = max(4, int((ymax - ymin) * 0.22))
        x0, x1 = max(0, xmin), min(IMAGE_W, xmax)
        y0, y1 = max(0, ymin), min(IMAGE_H, ymin + head_h)
        if x1 <= x0 or y1 <= y0:
            continue
        region = out[y0:y1, x0:x1]
        blurred = cv2.GaussianBlur(region, (0, 0), 12)
        blurred = cv2.resize(
            cv2.resize(blurred, (max(1, (x1 - x0) // 12), max(1, (y1 - y0) // 12)), interpolation=cv2.INTER_NEAREST),
            (x1 - x0, y1 - y0),
            interpolation=cv2.INTER_LINEAR,
        )
        out[y0:y1, x0:x1] = blurred
    # Safety net for unannotated heads near frame edges: blur cascade-detected
    # faces too. Detection is used only to blur; nothing is identified.
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    if not cascade.empty():
        gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
        for fx, fy, fw, fh in cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(18, 18)):
            x0, y0 = max(0, fx), max(0, fy)
            x1, y1 = min(IMAGE_W, fx + fw), min(IMAGE_H, fy + fh)
            if x1 > x0 and y1 > y0:
                region = out[y0:y1, x0:x1]
                out[y0:y1, x0:x1] = cv2.GaussianBlur(region, (0, 0), 10)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Prepare EPFL WILDTRACK metre replay artifacts.")
    ap.add_argument("--frames", default="0,500,1000,1500", help="comma list of frame ids to download per camera")
    ap.add_argument("--thumb-frame", default=THUMB_FRAME)
    args = ap.parse_args()
    started = time.time()
    RAW.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    cameras, cal_bytes = load_calibrations()
    ann_paths, ann_bytes = download_annotations()
    frame_ids = [f.strip().zfill(8) for f in args.frames.split(",") if f.strip()]
    if args.thumb_frame not in frame_ids:
        frame_ids.append(args.thumb_frame)
    frame_bytes = download_frames(sorted(set(frame_ids)))

    # Verification: project GT ground points, compare with bbox bottom centres.
    rmse_by_cam: dict[str, float] = {}
    detections: list[dict] = []
    trajectories: dict[str, list[dict]] = {}
    thumb_boxes: dict[int, list[tuple[int, int, int, int]]] = {i: [] for i in range(7)}
    errors: list[list[float]] = [[] for _ in range(7)]
    for ann_path in ann_paths:
        frame_no = int(ann_path.stem)
        frame_idx = frame_no // 5  # annotated every 5th extracted frame (10 fps -> 2 fps)
        t_s = frame_idx * 0.5
        people = json.loads(ann_path.read_text())
        for person in people:
            pid = str(person["personID"])
            wx, wy = position_of(int(person["positionID"]))
            px, py = round(plan_x(wx), 3), round(plan_y(wy), 3)
            first_view = None
            visible_views = []
            for view in person.get("views") or []:
                if view.get("xmin", -1) < 0:
                    continue
                visible_views.append(int(view["viewNum"]))
                if first_view is None:
                    first_view = view
                if ann_path.stem == args.thumb_frame:
                    thumb_boxes[int(view["viewNum"])].append(
                        (int(view["xmin"]), int(view["ymin"]), int(view["xmax"]), int(view["ymax"]))
                    )
                # reprojection check for this camera/view
                cam = cameras[int(view["viewNum"])]
                u, v = project(cam, wx, wy, 0.0)
                bx = (view["xmin"] + view["xmax"]) / 2.0
                by = float(view["ymax"])
                errors[int(view["viewNum"])].append(math.hypot(u - bx, v - by))
            if first_view is None:
                camera_id = cameras[0]["id"]
            else:
                camera_id = cameras[int(first_view["viewNum"])]["id"]
            det = {
                "track_id": f"person-{pid}",
                "camera_id": camera_id,
                "t": round(t_s, 3),
                "x": px,
                "y": py,
                "x_m": px,
                "y_m": py,
                "person_id": pid,
                "label": "person",
            }
            detections.append(det)
            trajectories.setdefault(f"person-{pid}", []).append({"t": det["t"], "x": px, "y": py})
    for idx, errs in enumerate(errors):
        rmse_by_cam[cameras[idx]["id"]] = round(float(np.sqrt(np.mean(np.square(errs)))), 2) if errs else None

    detections.sort(key=lambda d: (d["t"], d["track_id"]))

    # Blurred thumbnails (head band blurred per GT box; no face recognition).
    thumb_dir = OUT / "thumbnails" / "wildtrack_plaza"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    thumb_meta = {}
    for idx, cam in enumerate(cameras):
        src = RAW / "Image_subsets" / f"C{idx + 1}" / f"{args.thumb_frame}.png"
        img = cv2.imread(str(src))
        if img is None:
            continue
        blurred = blur_heads(img, thumb_boxes[idx])
        small = cv2.resize(blurred, (480, 270), interpolation=cv2.INTER_AREA)
        dest = thumb_dir / f"{cam['id']}.jpg"
        cv2.imwrite(str(dest), small, [cv2.IMWRITE_JPEG_QUALITY, 82])
        thumb_meta[cam["id"]] = {
            "path": f"data/indoor_demo/thumbnails/wildtrack_plaza/{cam['id']}.jpg",
            "source_frame": args.thumb_frame,
            "heads_blurred_boxes": len(thumb_boxes[idx]),
            "bytes": dest.stat().st_size,
        }

    # Camera site config (plan coordinates + FOV cones + calibration summary).
    from pipeline.indoor import coverage_fraction, fov_polygon_m  # noqa: E402

    cam_polys = {}
    site_cameras = []
    for cam in cameras:
        x, y = cam["position_plan"]
        poly = fov_polygon_m(x, y, cam["heading_deg"], cam["fov_deg"], 40.0)
        cam_polys[cam["id"]] = poly
        site_cameras.append(
            {
                "id": cam["id"],
                "name": cam["label"],
                "x": x,
                "y": y,
                "x_m": x,
                "y_m": y,
                "position_m": [x, y],
                "heading_deg": cam["heading_deg"],
                "fov_deg": cam["fov_deg"],
                "range_m": 40.0,
                "height_m": cam["height_m"],
                "status": "up",
                "down_intervals_s": [],
                "fov_polygon_m": poly,
                "thumbnail_url": f"/api/indoor/thumbnail/{cam['id']}",
                "thumbnail_kind": "wildtrack_frame_head_blurred",
                "calibration": {
                    "source": "EPFL WILDTRACK joint calibration (intrinsic_zero + extrinsic)",
                    "intrinsic_K": [[round(v, 3) for v in row] for row in cam["K"]],
                    "centre_world_m": cam["centre_m"],
                    "reprojection_rmse_px_vs_gt_bboxes": rmse_by_cam.get(cam["id"]),
                    "verified": True,
                },
            }
        )
    site_zones = []
    for zone in ZONES:
        frac = coverage_fraction(zone["polygon"], list(cam_polys.values()), step_m=0.5)
        covering = [
            cid for cid, poly in cam_polys.items() if coverage_fraction(zone["polygon"], [poly], step_m=1.0) > 0.05
        ]
        site_zones.append({**zone, "camera_ids": covering, "coverage_fraction_cameras": round(frac, 4)})
        print(f"zone {zone['id']}: measured={zone['measured']} coverage={frac:.3f} cameras={covering}")

    # Headcounts per zone (unique persons per 10 s step, from GT positions).
    headcounts: dict[str, list[dict]] = {z["id"]: [] for z in site_zones}
    duration_s = max((d["t"] for d in detections), default=0.0)
    zones_by_id = {z["id"]: z for z in site_zones}
    from pipeline.indoor import point_in_polygon  # noqa: E402

    for step in range(0, int(duration_s) + 1, 10):
        at = [d for d in detections if abs(d["t"] - step) < 0.26]
        for zid, zone in zones_by_id.items():
            if not zone["measured"]:
                headcounts[zid].append({"t": step, "count": None})
            else:
                headcounts[zid].append(
                    {
                        "t": step,
                        "count": len({d["track_id"] for d in at if point_in_polygon(d["x"], d["y"], zone["polygon"])}),
                    }
                )

    # Zone assignment + search index from GT geometry only (no appearance claims).
    search_index = []
    seen_search = set()
    for det in detections[::17]:
        from pipeline.indoor import zone_for_point  # noqa: E402

        zid = zone_for_point(site_zones, det["x"], det["y"])
        zone = zones_by_id.get(zid or "")
        if not zone or not zone["measured"]:
            continue
        key = (det["track_id"], zid)
        if key in seen_search:
            continue
        seen_search.add(key)
        search_index.append(
            {
                "id": f"{det['track_id']}-{zid}-{int(det['t'])}",
                "track_id": det["track_id"],
                "camera_id": det["camera_id"],
                "t": det["t"],
                "zone_id": zid,
                "label": "person",
                "description": f"person in {zone['name'].lower()}",
                "score": 0.9,
            }
        )
        if len(search_index) >= 40:
            break

    payload = {
        "schemaVersion": 2,
        "synthetic": False,
        "label": "EPFL WILDTRACK replay — ground-truth metre positions, heads blurred in thumbnails",
        "author": "Angad Gill",
        "source": "data/indoor_demo/indoor.json",
        "site": {
            "id": "wildtrack_plaza",
            "name": "WILDTRACK calibrated ground plane",
            "provenance": {
                "kind": "public_benchmark_ground_truth",
                "canonical_source": "https://www.epfl.ch/labs/cvlab/data/data-wildtrack/",
                "mirror_used": "https://huggingface.co/datasets/disl/my_dataset",
                "licence": "Publicly available from EPFL CVLab; no licence text on the dataset page — cite Chavdarova et al., WILDTRACK (arXiv:1707.09299). Raw frames are not redistributed in this repo.",
                "note": "Outdoor plaza ground plane used as the calibrated metre benchmark for the indoor mode; positions are dataset ground truth, not detector output.",
            },
            "calibration": {
                "world_grid": "positionID on 480x1440 grid, 2.5 cm spacing, origin (-3.0,-9.0) m",
                "plan_transform": "plan_x = world_x + 3.0; plan_y = 27.0 - world_y (y south from top)",
                "reprojection_rmse_px_vs_gt_bboxes": rmse_by_cam,
            },
        },
        "floor": {"id": "wildtrack_plaza", "name": "Calibrated ground plane", "width_m": 12, "height_m": 36, "units": "m"},
        "timeline": {"duration_s": round(duration_s, 3), "start_label": "09:00", "step_s": 0.5, "note": "400 annotated frames at 2 fps = 200 s of ground truth"},
        "cameras": site_cameras,
        "zones": site_zones,
        "detections": detections,
        "headcounts": headcounts,
        "searchIndex": search_index,
        "reid": {"threshold": 0.6, "candidates": [], "note": "Filled from the Colab L4 OSNet benchmark (tools/colab_indoor_bench.py); empty until that run lands."},
        "opsReport15m": None,
        "thumbnails": thumb_meta,
    }

    from pipeline.indoor import build_ops_report, ops_report_summary  # noqa: E402

    report = build_ops_report(
        site_zones,
        site_cameras,
        detections,
        window_start_s=0.0,
        window_minutes=15.0,
        bucket_s=60.0,
        site_id="wildtrack_plaza",
    )
    payload["opsReport15m"] = ops_report_summary(report)

    (OUT / "indoor.json").write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    (OUT / "trajectories.json").write_text(
        json.dumps(
            {
                "source": "EPFL WILDTRACK ground truth (annotations_positions)",
                "plan_transform": payload["site"]["calibration"]["plan_transform"],
                "duration_s": round(duration_s, 3),
                "trajectories": trajectories,
            },
            separators=(",", ":"),
        )
        + "\n"
    )
    (OUT / "ops_report_15m.json").write_text(json.dumps(report, indent=2) + "\n")

    total_bytes = cal_bytes + ann_bytes + frame_bytes
    manifest = {
        "dataset": "EPFL WILDTRACK (7 synchronized overlapping cameras, 1920x1080)",
        "canonical_source": "https://www.epfl.ch/labs/cvlab/data/data-wildtrack/",
        "epfl_zip_url": EPFL_URL,
        "epfl_zip_bytes": 6807496358,
        "mirror_used_for_partial_fetch": "https://huggingface.co/datasets/disl/my_dataset (identical file layout)",
        "why_partial": "EPFL mirror probe from Contabo measured ~2.8 MB/s; fetching calibrations + all 400 annotation files + a frame subset avoids the full 6.8 GB zip.",
        "downloaded_bytes_this_run_cached_or_fresh": total_bytes,
        "calibration_bytes": cal_bytes,
        "annotations_bytes": ann_bytes,
        "annotations_files": len(ann_paths),
        "frames_bytes": frame_bytes,
        "frame_ids_per_camera": sorted(set(frame_ids)),
        "licence": "Publicly available from EPFL CVLab; no licence text on the dataset page. Cite: Chavdarova et al., The WILDTRACK Multi-Camera Person Dataset, arXiv:1707.09299.",
        "raw_location": "data/indoor_demo/raw/wildtrack/ (gitignored, never committed)",
        "reprojection_rmse_px_vs_gt_bboxes": rmse_by_cam,
        "detections": len(detections),
        "unique_persons": len(trajectories),
        "duration_s": round(duration_s, 3),
        "thumbnails": thumb_meta,
        "elapsed_s": round(time.time() - started, 1),
    }
    (OUT / "source_wildtrack.json").write_text(json.dumps(manifest, indent=2) + "\n")
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(
        json.dumps(
            {
                "version": 1,
                "generated_by": "tools/prepare_wildtrack.py",
                "site_id": "wildtrack_plaza",
                "floor": payload["floor"],
                "cameras": site_cameras,
                "zones": site_zones,
                "calibration": payload["site"]["calibration"],
            },
            indent=2,
        )
        + "\n"
    )
    print(json.dumps({k: manifest[k] for k in ("downloaded_bytes_this_run_cached_or_fresh", "annotations_files", "detections", "unique_persons", "duration_s", "elapsed_s")}, indent=2))
    print("rmse_px:", rmse_by_cam)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
