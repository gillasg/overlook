import json
import math
from pathlib import Path


from pipeline.geo import (
    CameraPose,
    GroundHomography,
    camera_from_config,
    ground_to_pixel,
    haversine_m,
    pixel_to_ground,
    pose_homography_pairs,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config" / "clusters.json").read_text())


def all_cameras():
    for cluster in CONFIG["clusters"].values():
        yield from cluster["cameras"]


def test_cluster_counts_match_audit():
    c = CONFIG["clusters"]
    assert c["shinjuku"]["camera_count"] == 8
    assert c["shinjuku"]["hd_camera_count"] == 8
    assert c["times_square"]["camera_count"] == 18  # 14 NYC DOT + 4 HD YouTube
    assert c["times_square"]["hd_camera_count"] == 4
    dot = [cam for cam in c["times_square"]["cameras"] if cam["source"]["kind"] == "nyc_dot_jpeg"]
    assert len(dot) == 14
    assert c["shibuya"]["camera_count"] == 4
    assert c["caltrans_d12_santa_ana"]["camera_count"] == 7
    assert c["caltrans_d11_san_diego"]["camera_count"] == 9


def test_every_homography_is_exact_and_inside_frame():
    for cam in all_cameras():
        H = camera_from_config(cam)
        assert H.rmse_m < 0.05, (cam["id"], H.rmse_m)
        for x, y in cam["homography"]["pixel_pts"]:
            assert 0 <= x <= cam["pose"]["image_w"]
            assert 0 <= y <= cam["pose"]["image_h"]
        lat, lon = H.project_latlng(cam["pose"]["image_w"] / 2, cam["pose"]["image_h"] * 0.9)
        limit = 450 if cam.get("tier") == "vehicle_hd" else 260
        assert haversine_m(cam["lat"], cam["lon"], lat, lon) < limit


def test_fov_rings_are_closed():
    for cam in all_cameras():
        ring = cam["camera_fov_polygon"]
        assert len(ring) >= 5
        assert ring[0] == ring[-1], cam["id"]


def test_pose_projection_roundtrip():
    pose = CameraPose(35.6940, 139.7009, 12.0, 25.0, 70.0, -14.0)
    for forward, lateral in [(20.0, -5.0), (35.0, 8.0), (60.0, 0.0)]:
        u, v = ground_to_pixel(pose, forward, lateral)
        f2, x2 = pixel_to_ground(pose, u, v)
        assert math.isclose(f2, forward, rel_tol=1e-6, abs_tol=1e-6)
        assert math.isclose(x2, lateral, rel_tol=1e-6, abs_tol=1e-6)


def test_pose_homography_pairs_are_consistent():
    pose = CameraPose(40.7580, -73.9855, 8.0, 0.0, 55.0, -12.0, 352, 240)
    pixels, gps = pose_homography_pairs(pose)
    H = GroundHomography(pixels, gps)
    assert H.rmse_m < 0.05
    for (x, y), (lon, lat) in zip(pixels, gps):
        plat, plon = H.project_latlng(x, y)
        assert haversine_m(lat, lon, plat, plon) < 0.1


def test_cluster_geometry_is_tight():
    ts = CONFIG["clusters"]["times_square"]
    dot = [c for c in ts["cameras"] if c["source"]["kind"] == "nyc_dot_jpeg"]
    for cam in dot:
        assert haversine_m(ts["center"]["lat"], ts["center"]["lon"], cam["lat"], cam["lon"]) <= 305
    sh = CONFIG["clusters"]["shinjuku"]["cameras"]
    max_pair = max(
        haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
        for i, a in enumerate(sh) for b in sh[i + 1 :]
    )
    assert max_pair <= 600
    sb = CONFIG["clusters"]["shibuya"]["cameras"]
    max_sb = max(
        haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
        for i, a in enumerate(sb) for b in sb[i + 1 :]
    )
    assert max_sb <= 400


def test_source_ids_are_unique():
    ids = [
        c["source"].get("video_id")
        or c["source"].get("uuid")
        or c["source"].get("stream_url")
        or c["id"]
        for c in all_cameras()
    ]
    assert len(ids) == len(set(ids))


def test_haversine_known_distance():
    # Shibuya Center-gai to Shibuya crossing is roughly 150-250 m.
    d = haversine_m(35.6597, 139.6992, 35.6595, 139.7005)
    assert 100 < d < 200
