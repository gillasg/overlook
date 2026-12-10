"""Loader, dedupe and pagination tests for the merged camera catalogue."""

import json
import os

os.environ["OVERLOOK_LIVE"] = "0"
os.environ["OVERLOOK_GLOBAL_CATALOG"] = "0"
os.environ["OVERLOOK_SNAPSHOT_FETCH"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.app import CAMERAS_PAGE_SIZE, _paginate, app  # noqa: E402
from server.camera_catalog import load_camera_catalog  # noqa: E402
from server.views import catalog_served  # noqa: E402


def _row(n: int, **overrides) -> dict:
    row = {
        "id": f"cam-{n}",
        "name": f"Cam {n}",
        "operator": "Public Operator",
        "cluster": "testville",
        "lat": 10.0 + n,
        "lon": 20.0 + n,
        "heading_deg": 0,
        "heading_known": True,
        "fov_deg": 52.0,
        "camera_fov_polygon": [
            [20.0 + n, 10.0 + n],
            [20.1 + n, 10.0 + n],
            [20.1 + n, 10.1 + n],
            [20.0 + n, 10.0 + n],
        ],
        "tier": "snapshot",
        "dynamic": True,
        "source": {
            "kind": "fl511_jpeg",
            "image_url": f"https://example.test/{n}.jpg",
            "page_url": "https://example.test/",
            "fps": 0.2,
            "verified_live": True,
            "snapshot_only": True,
        },
    }
    row.update(overrides)
    return row


EXISTING = {
    "cam-0": {
        **_row(0),
        "cluster": "testville",
    },
    "existing-loc": {
        **_row(99),
        "id": "existing-loc",
        "name": "Same Name",
        "lat": 40.0,
        "lon": -70.0,
        "source": {
            "kind": "nyc_dot_jpeg",
            "image_url": "https://example.test/existing-loc.jpg",
            "verified_live": True,
            "snapshot_only": True,
        },
    },
}


def _write_fixture(path):
    lines = [
        json.dumps(_row(1)),
        json.dumps(_row(2, lat=None, lon=None)),  # no coordinates, still searchable
        json.dumps(_row(0)),  # duplicate id vs existing
        json.dumps(
            _row(3, source={**_row(3)["source"], "image_url": "https://example.test/1.jpg"})
        ),  # duplicate url
        json.dumps(_row(4, name="Same Name", lat=40.0, lon=-70.0)),  # duplicate location
        json.dumps(
            _row(5, source={**_row(5)["source"], "verified_live": False})
        ),  # unverified source
        json.dumps(
            _row(6, source={**_row(6)["source"], "image_url": ""})
        ),  # no media url
        json.dumps(_row(7, lat=999)),  # coordinates out of range
        json.dumps({k: v for k, v in _row(8).items() if k != "fov_deg"}),  # missing keys
        json.dumps(_row(9, name="   ")),  # empty name
        "{not json",  # malformed line
        json.dumps({k: v for k, v in _row(10).items() if k != "id"}),  # missing id
        json.dumps(
            _row(1, name="Duplicate In File", lat=55.0, lon=66.0)
        ),  # duplicate id within file
        json.dumps(
            _row(11, source={**_row(11)["source"], "image_url": "https://example.test/1.jpg"})
        ),  # duplicate url within file
        json.dumps(_row(12, name="Cam 1", lat=11.0, lon=21.0)),  # duplicate location within file
    ]
    path.write_text("\n".join(lines) + "\n")
    return path


def test_loader_validates_dedupes_and_counts(tmp_path):
    path = _write_fixture(tmp_path / "catalog.jsonl")
    result = load_camera_catalog(path, EXISTING)
    report = result["report"]
    assert report["rows"] == 15
    assert report["loaded"] == 2
    assert report["skipped"] == 13
    assert report["reasons"] == {
        "duplicate_id": 2,
        "duplicate_url": 2,
        "duplicate_location": 2,
        "unverified_source": 1,
        "no_media_url": 1,
        "invalid_coordinates": 1,
        "missing_keys": 1,
        "missing_name": 1,
        "bad_json": 1,
        "missing_id": 1,
    }
    assert report["with_coordinates"] == 1
    assert report["without_coordinates"] == 1
    assert report["matched_existing"] == 1
    assert report["clusters"] == 1
    assert report["error"] is None

    by_id = {cam["id"]: cam for cam in result["cameras"]}
    assert set(by_id) == {"cam-1", "cam-2"}
    assert by_id["cam-1"]["has_coordinates"] is True
    assert by_id["cam-1"]["cluster_name"] == "Testville"
    assert by_id["cam-1"]["catalog"] is True
    assert by_id["cam-2"]["has_coordinates"] is False
    assert by_id["cam-2"]["lat"] is None and by_id["cam-2"]["lon"] is None
    meta = result["clusters"][0]
    assert meta["camera_count"] == 2
    assert meta["center"] == {"lat": 11.0, "lon": 21.0}  # only the mappable row


def test_loader_missing_file_is_reported_not_raised(tmp_path):
    result = load_camera_catalog(tmp_path / "nope.jsonl", EXISTING)
    assert result["cameras"] == []
    assert result["report"]["rows"] == 0
    assert "error" in result["report"] and result["report"]["error"]


def test_catalog_served_formula_counts_duplicates_as_served():
    class FakeState:
        catalog_stats = {
            "enabled": True,
            "rows": 15,
            "reasons": {"duplicate_id": 2, "bad_json": 1, "missing_keys": 1},
        }

    assert catalog_served(FakeState()) == 13  # 15 rows - 2 invalid
    FakeState.catalog_stats = {}
    assert catalog_served(FakeState()) == 0


def test_state_applies_catalog_and_marks_no_coordinates(monkeypatch, tmp_path):
    from server import state as state_module

    path = _write_fixture(tmp_path / "catalog.jsonl")
    monkeypatch.setattr(state_module, "CAMERA_CATALOG_PATH", path)
    monkeypatch.setenv("OVERLOOK_CAMERA_CATALOG", "1")
    radar = state_module.RadarState()
    radar.load()
    assert {"cam-1", "cam-2"} <= set(radar.cameras)
    assert radar.catalog_stats["loaded"] == 4  # config has none of the fixture duplicates
    assert radar.catalog_stats["reasons"]["duplicate_id"] == 1  # within-file duplicate
    public = radar.camera_public(radar.cameras["cam-1"])
    assert public["has_coordinates"] is True
    assert public["snapshot_only"] is True
    assert public["snapshot_feed_live"] is False  # snapshot fetch is off in tests
    assert public["status"] == "degraded"
    monkeypatch.setenv("OVERLOOK_SNAPSHOT_FETCH", "1")
    public = radar.camera_public(radar.cameras["cam-1"])
    assert public["snapshot_feed_live"] is True
    assert public["status"] == "live"
    no_coord = radar.camera_public(radar.cameras["cam-2"])
    assert no_coord["has_coordinates"] is False
    assert no_coord["lat"] is None and no_coord["lon"] is None
    assert radar.cluster_meta["testville"]["camera_count"] == 4
    counts = radar.status_counts_by_cluster()["testville"]
    assert counts == {"live": 4, "degraded": 0, "archive": 0, "offline": 0}
    monkeypatch.setenv("OVERLOOK_SNAPSHOT_FETCH", "0")
    counts = radar.status_counts_by_cluster()["testville"]
    assert counts == {"live": 0, "degraded": 4, "archive": 0, "offline": 0}


def test_paginate_threshold_and_offsets():
    small = [{"id": str(i)} for i in range(5)]
    page, meta = _paginate(small, None, 0)
    assert page == small and meta["limit"] is None and meta["truncated"] is False

    large = [{"id": str(i)} for i in range(CAMERAS_PAGE_SIZE + 3)]
    page, meta = _paginate(large, None, 0)
    assert len(page) == CAMERAS_PAGE_SIZE
    assert meta == {
        "total": CAMERAS_PAGE_SIZE + 3,
        "offset": 0,
        "limit": CAMERAS_PAGE_SIZE,
        "truncated": True,
        "next_offset": CAMERAS_PAGE_SIZE,
    }
    page, meta = _paginate(large, 2, CAMERAS_PAGE_SIZE + 2)
    assert [p["id"] for p in page] == [str(CAMERAS_PAGE_SIZE + 2)]
    assert meta["truncated"] is False and meta["next_offset"] is None


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_api_cameras_pagination_shape(client):
    full = client.get("/api/cameras").json()
    total = full["total"]
    assert full["count"] == total == len(full["cameras"])
    assert full["limit"] is None and full["truncated"] is False

    page = client.get("/api/cameras", params={"limit": 5, "offset": 2}).json()
    assert page["count"] == 5
    assert page["total"] == total
    assert page["offset"] == 2 and page["limit"] == 5
    assert page["next_offset"] == 7 and page["truncated"] is True
    assert [c["id"] for c in page["cameras"]] == [c["id"] for c in full["cameras"][2:7]]

    tail = client.get("/api/cameras", params={"limit": 5, "offset": total - 2}).json()
    assert tail["count"] == 2 and tail["truncated"] is False


def test_api_cameras_bbox_and_map_only(client):
    full = client.get("/api/cameras").json()["cameras"]
    cam = next(c for c in full if c["has_coordinates"])
    delta = 0.001
    bbox = f"{cam['lon'] - delta},{cam['lat'] - delta},{cam['lon'] + delta},{cam['lat'] + delta}"
    res = client.get("/api/cameras", params={"bbox": bbox}).json()
    assert res["total"] >= 1
    assert cam["id"] in {c["id"] for c in res["cameras"]}

    map_only = client.get("/api/cameras", params={"map_only": "true"}).json()
    assert map_only["total"] <= sum(1 for c in full if c["has_coordinates"])
    assert all(c["has_coordinates"] for c in map_only["cameras"])

    bad = client.get("/api/cameras", params={"bbox": "1,2,3"}).json()
    assert "bbox" in str(bad)


def test_api_cluster_endpoint_pages(client):
    cluster_id = client.get("/api/clusters").json()["clusters"][0]["id"]
    first = client.get(f"/api/clusters/{cluster_id}", params={"limit": 2, "offset": 0}).json()
    assert first["camera_total"] == first["total"] >= 1
    assert len(first["cameras"]) <= 2
    if first["total"] > 2:
        assert first["truncated"] is True
        second = client.get(f"/api/clusters/{cluster_id}", params={"limit": 2, "offset": 2}).json()
        ids = {c["id"] for c in first["cameras"]}
        assert not ids & {c["id"] for c in second["cameras"]}
