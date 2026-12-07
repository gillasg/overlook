import os

import pytest

os.environ["OVERLOOK_LIVE"] = "0"
from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402

SAMPLE_CAM = "shinjuku-kabukicho-2"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_frame_endpoint_serves_real_jpeg(client):
    res = client.get(f"/api/cameras/{SAMPLE_CAM}/frame")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/jpeg"
    assert res.content.startswith(b"\xff\xd8")
    assert len(res.content) > 5000
    assert res.headers["x-camera-id"] == SAMPLE_CAM
    assert res.headers["x-frame-source"] in ("sample", "still", "crop", "live")
    assert res.headers["x-feed-state"] in ("LIVE", "ARCHIVE")
    assert res.headers["cache-control"].startswith("no-store")
    assert int(res.headers["x-frame-count"]) >= 1
    assert client.get(f"/api/cameras/{SAMPLE_CAM}").json()["frame_available"] is True


def test_frame_index_changes_payload(client):
    first = client.get(f"/api/cameras/{SAMPLE_CAM}/frame?index=0")
    second = client.get(f"/api/cameras/{SAMPLE_CAM}/frame?index=1")
    assert first.status_code == second.status_code == 200
    assert first.headers["x-frame-index"] == "0"
    assert second.headers["x-frame-index"] == "1"
    assert first.content != second.content


def test_annotated_frame_has_badge_overlay(client):
    res = client.get(f"/api/cameras/{SAMPLE_CAM}/frame?annotate=1")
    assert res.status_code == 200
    assert res.headers["x-feed-state"] in ("LIVE", "ARCHIVE")
    assert res.content.startswith(b"\xff\xd8")
    assert len(res.content) > 5000


def test_frame_unknown_camera(client):
    assert client.get("/api/cameras/not-a-camera/frame").status_code == 404


def test_camera_telemetry_shape(client):
    data = client.get(f"/api/cameras/{SAMPLE_CAM}/telemetry").json()
    assert data["camera"]["id"] == SAMPLE_CAM
    assert data["badge"] in ("LIVE", "ARCHIVE")
    assert data["frame"]["source"] in ("sample", "still", "crop", "live")
    assert data["telemetry"]["resolution"]
    assert isinstance(data["detections"], list)
    assert data["crowd"]["camera_id"] == SAMPLE_CAM
    assert client.get("/api/cameras/not-a-camera/telemetry").status_code == 404
