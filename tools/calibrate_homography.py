#!/usr/bin/env python3
"""Interactive 4-point homography calibration for any camera in config/clusters.json.

Click four landmarks in the camera image, type their real GPS coordinates, and the
camera's pixel->GPS transform is solved, validated and written back. Example:

    .venv/bin/python tools/calibrate_homography.py \
        --cluster shibuya --camera shibuya-center-gai-arch

Non-interactive mode (useful on a headless VPS or when replaying saved clicks):

    .venv/bin/python tools/calibrate_homography.py --cluster shinjuku \
        --camera shinjuku-kabukicho-2 \
        --pixel 100,900 --pixel 1820,900 --pixel 1500,600 --pixel 400,600 \
        --gps 35.6940,139.7012 --gps 35.6941,139.7024 \
        --gps 35.6950,139.7022 --gps 35.6949,139.7010

The helper refuses to mark a camera verified if the reprojection RMSE is above
``--max-rmse`` metres (default 8 m).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.geo import GroundHomography, haversine_m  # noqa: E402

CONFIG = ROOT / "config" / "clusters.json"


def load_camera(cluster: str, camera_id: str) -> tuple[dict, dict]:
    data = json.loads(CONFIG.read_text())
    if cluster not in data["clusters"]:
        raise SystemExit(f"unknown cluster {cluster!r}")
    for cam in data["clusters"][cluster]["cameras"]:
        if cam["id"] == camera_id:
            return data, cam
    raise SystemExit(f"unknown camera {camera_id!r} in {cluster}")


def default_image(camera: dict) -> Path:
    p = ROOT / "data" / "samples" / camera["id"] / "still.jpg"
    if p.exists():
        return p
    frames = sorted((ROOT / "data" / "samples" / camera["id"]).glob("frame_*.jpg"))
    if frames:
        return frames[0]
    raise SystemExit(f"no sample image for {camera['id']}; capture samples first")


def interactive_clicks(image_path: Path) -> list[tuple[float, float]]:
    import cv2

    img = cv2.imread(str(image_path))
    if img is None:
        raise SystemExit(f"cannot read {image_path}")
    max_w, max_h = 1400, 900
    scale = min(max_w / img.shape[1], max_h / img.shape[0], 1.0)
    shown = cv2.resize(img, None, fx=scale, fy=scale) if scale < 1 else img.copy()
    clicks: list[tuple[float, float]] = []

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and len(clicks) < 4:
            clicks.append((x / scale, y / scale))
            cv2.circle(shown, (x, y), 7, (0, 255, 120), -1)
            cv2.putText(
                shown, str(len(clicks)), (x + 10, y - 10),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 120), 2,
            )
            cv2.imshow("Overlook calibration - click 4 ground landmarks", shown)

    cv2.imshow("Overlook calibration - click 4 ground landmarks", shown)
    cv2.setMouseCallback("Overlook calibration - click 4 ground landmarks", on_mouse)
    print("Click 4 well-separated ground landmarks (crosswalk corners, curb marks).")
    print("Press any key after the fourth click, or q to abort.")
    while True:
        key = cv2.waitKey(20) & 0xFF
        if key in (ord("q"), 27):
            cv2.destroyAllWindows()
            raise SystemExit("aborted")
        if len(clicks) == 4 and key != 255:
            break
    cv2.destroyAllWindows()
    return clicks


def solve_and_report(
    camera: dict, pixel_pts, gps_pts, max_rmse: float, method: str = "landmark"
) -> GroundHomography:
    H = GroundHomography(pixel_pts, gps_pts)
    print("\ncalibration result")
    print(f"  camera: {camera['id']} ({camera['name']})")
    print(f"  reprojection RMSE: {H.rmse_m:.2f} m")
    for i, ((x, y), (lon, lat)) in enumerate(zip(pixel_pts, gps_pts), 1):
        plon, plat = H.project(x, y)
        err = haversine_m(lat, lon, plat, plon)
        print(f"  p{i}: pixel=({x:.0f},{y:.0f}) gps=({lat:.7f},{lon:.7f}) err={err:.2f} m")
    h, w = camera["pose"]["image_h"], camera["pose"]["image_w"]
    for label, (x, y) in {
        "bottom-centre": (w / 2, h * 0.95),
        "mid-centre": (w / 2, h * 0.65),
        "bottom-left": (w * 0.1, h * 0.95),
        "bottom-right": (w * 0.9, h * 0.95),
    }.items():
        lat, lon = H.project_latlng(x, y)
        print(f"  {label:14s} -> ({lat:.7f}, {lon:.7f})")
    if H.rmse_m > max_rmse:
        print(
            f"\nWARNING: RMSE {H.rmse_m:.1f} m exceeds --max-rmse {max_rmse:.1f} m; "
            "the camera will be saved as unverified."
        )
    return H


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cluster", required=True)
    ap.add_argument("--camera", required=True)
    ap.add_argument("--image", default=None, help="camera image (default: data/samples/<id>/still.jpg)")
    ap.add_argument("--pixel", action="append", default=None, help="x,y (repeat 4 times, non-interactive)")
    ap.add_argument("--gps", action="append", default=None, help="lat,lon (repeat 4 times, non-interactive)")
    ap.add_argument("--max-rmse", type=float, default=8.0)
    ap.add_argument("--write", action="store_true", help="write the calibration back to config/clusters.json")
    args = ap.parse_args(argv)

    data, cam = load_camera(args.cluster, args.camera)
    print(f"loaded {cam['id']} ({cam['name']}) from {args.cluster}")
    print(f"current: {cam['homography']['method']} / verified={cam['homography']['verified']}")

    if args.pixel or args.gps:
        if not args.pixel or not args.gps or len(args.pixel) != 4 or len(args.gps) != 4:
            raise SystemExit("provide exactly 4 --pixel and 4 --gps pairs")
        pixel_pts = [[float(v) for v in p.split(",")] for p in args.pixel]
        gps_pts = []
        for g in args.gps:
            lat, lon = [float(v) for v in g.split(",")]
            gps_pts.append([lon, lat])
    else:
        image_path = Path(args.image) if args.image else default_image(cam)
        print(f"image: {image_path}")
        pixel_pts = interactive_clicks(image_path)
        gps_pts = []
        for i, (x, y) in enumerate(pixel_pts, 1):
            while True:
                raw = input(f"GPS for point {i} at pixel ({x:.0f},{y:.0f}) as lat,lon: ").strip()
                try:
                    lat, lon = [float(v.strip()) for v in raw.split(",")]
                    gps_pts.append([lon, lat])
                    break
                except Exception:  # noqa: BLE001
                    print("  could not parse; expected e.g. 35.694012,139.701234")

    H = solve_and_report(cam, pixel_pts, gps_pts, args.max_rmse)
    verified = H.rmse_m <= args.max_rmse
    if args.write:
        cam["homography"] = {
            **H.to_dict(),
            "method": "landmark",
            "verified": verified,
            "notes": "4-point landmark calibration from tools/calibrate_homography.py",
        }
        cam["calibration"] = {
            "status": "landmark" if verified else "landmark-rejected",
            "verified": verified,
            "method": "4-point landmark click",
        }
        CONFIG.write_text(json.dumps(data, indent=2) + "\n")
        print(f"\nwrote {CONFIG} (verified={verified})")
    else:
        print("\n(dry run; pass --write to persist)")
    return 0 if verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
