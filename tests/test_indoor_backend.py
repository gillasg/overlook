"""Indoor backend: ops report semantics, metre geometry, API endpoints.

Author: Angad Gill
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pipeline.indoor import (
    build_ops_report,
    coverage_fraction,
    evaluate_reid_pairs,
    fov_polygon_m,
    point_in_polygon,
)
from server.app import app
from server.indoor import load_indoor_payload

ROOT = Path(__file__).resolve().parents[1]

ZONES = [
    {"id": "z-open", "name": "Open floor", "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]], "measured": True, "camera_ids": ["cam-a"]},
    {"id": "z-blind", "name": "Stockroom", "polygon": [[10, 0], [20, 0], [20, 10], [10, 10]], "measured": False},
]
CAMERAS = [{"id": "cam-a", "name": "A", "status": "up", "down_intervals_s": []}]
# p1 walks in from z-open into z-blind; p2 stays in z-open then leaves the plan.
DETECTIONS = [
    {"track_id": "p1", "t": 0, "x": 5, "y": 5},
    {"track_id": "p1", "t": 30, "x": 15, "y": 5},
    {"track_id": "p1", "t": 90, "x": 15, "y": 5},
    {"track_id": "p2", "t": 0, "x": 2, "y": 2},
    {"track_id": "p2", "t": 120, "x": 3, "y": 3},
    {"track_id": "p2", "t": 200, "x": 50, "y": 50},
]


def test_point_in_polygon_and_fov_cone():
    poly = [[0, 0], [10, 0], [10, 10], [0, 10]]
    assert point_in_polygon(5, 5, poly)
    assert point_in_polygon(0, 5, poly)  # boundary counts as inside
    assert not point_in_polygon(15, 5, poly)
    cone = fov_polygon_m(5, 5, heading_deg=0, fov_deg=90, range_m=10)
    assert cone[0] == cone[-1]  # closed ring
    # heading 0 = north = -y in plan coordinates: arc points sit above y=5
    assert cone[1][1] < 5 and cone[len(cone) // 2][1] < 5


def test_coverage_fraction_blind_spot_is_zero():
    zone = [[30, 30], [40, 30], [40, 40], [30, 40]]
    cone = fov_polygon_m(0, 0, heading_deg=0, fov_deg=60, range_m=10)
    assert coverage_fraction(zone, [cone]) == 0.0


def test_ops_report_never_zero_for_unmeasured_zone():
    report = build_ops_report(ZONES, CAMERAS, DETECTIONS, window_minutes=15, bucket_s=60)
    blind = next(z for z in report["zones"] if z["zone_id"] == "z-blind")
    assert blind["peak_occupancy"] is None
    assert blind["entries"] is None and blind["exits"] is None
    assert all(b["count"] is None and b["display"] == "Not measured" for b in blind["buckets"])
    open_zone = next(z for z in report["zones"] if z["zone_id"] == "z-open")
    assert open_zone["buckets"][0]["count"] == 2  # p1 + p2 at t=0
    assert open_zone["peak_occupancy"] == 2
    assert open_zone["entries"] == 0
    assert open_zone["exits"] == 2  # p1 crosses into the blind zone (t=30); p2 leaves the plan (t=200)


def test_ops_report_bucket_outside_replay_span_is_not_measured():
    report = build_ops_report(ZONES, CAMERAS, DETECTIONS, window_minutes=15, bucket_s=60)
    open_zone = next(z for z in report["zones"] if z["zone_id"] == "z-open")
    late = open_zone["buckets"][-1]  # 840-900 s, replay data ends at 200 s
    assert late["count"] is None and late["status"] == "not_measured"


def test_ops_report_covering_camera_down_means_not_measured():
    cams = [{"id": "cam-a", "name": "A", "status": "up", "down_intervals_s": [[0, 900]]}]
    report = build_ops_report(ZONES, cams, DETECTIONS, window_minutes=15, bucket_s=60)
    open_zone = next(z for z in report["zones"] if z["zone_id"] == "z-open")
    assert all(b["count"] is None for b in open_zone["buckets"])
    assert report["cameras"][0]["down_s"] == 900


def test_evaluate_reid_pairs_abstention_band():
    pairs = [
        {"similarity": 0.9, "same": True},
        {"similarity": 0.9, "same": False},
        {"similarity": 0.1, "same": False},
        {"similarity": 0.5, "same": True},  # abstained positive -> missed
    ]
    scored = evaluate_reid_pairs(pairs, tau_match=0.6, tau_reject=0.35)
    assert scored["precision"] == 0.5
    assert scored["recall"] == 0.5
    assert scored["abstained"] == 1 and scored["abstained_pct"] == 25.0


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_indoor_api_endpoints(client):
    sites = client.get("/api/indoor/sites").json()
    assert sites["sites"] and sites["sites"][0]["units"] == "m"
    plan = client.get("/api/indoor/plan").json()
    assert plan["cameras"] and plan["zones"]
    for cam in plan["cameras"]:
        assert {"id", "x", "y", "fov_deg", "heading_deg", "range_m"} <= set(cam)
    people = client.get("/api/indoor/people", params={"at_s": 10}).json()
    assert people["count"] >= 1
    assert all("x_m" in p and "y_m" in p for p in people["people"])
    report = client.get("/api/indoor/ops-report", params={"window_minutes": 15}).json()
    assert report["window_minutes"] == 15
    assert report["zones"]
    assert "cameras" in report


def test_real_replay_artifact_is_the_served_payload():
    payload = load_indoor_payload(ROOT / "data/indoor_demo/indoor.json", ROOT / "web/indoor-demo.json")
    assert payload["synthetic"] is False
    assert payload["site"]["id"] == "wildtrack_plaza"
    blind = [z for z in payload["zones"] if not z["measured"]]
    assert blind
    for zone in blind:
        series = payload["headcounts"][zone["id"]]
        assert series and all(p["count"] is None for p in series)
    assert payload["detections"]


def test_no_forbidden_names_in_indoor_surfaces():
    # Built from fragments so this file itself stays clean.
    bad = ["Floor" + "Sense", "Silicon" + " Bricks", "General" + " Machines", "Gay" + "sorn"]
    surfaces = [
        ROOT / "pipeline/indoor.py",
        ROOT / "server/indoor.py",
        ROOT / "tools/prepare_wildtrack.py",
        ROOT / "tools/colab_indoor_bench.py",
        ROOT / "docs/indoor-contract.md",
        ROOT / "data/indoor_demo/indoor.json",
        ROOT / "data/indoor_demo/source_wildtrack.json",
        ROOT / "config/indoor_wildtrack.json",
    ]
    for path in surfaces:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for word in bad:
            assert word not in text, f"{word!r} found in {path}"
