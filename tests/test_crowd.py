import os
import time

import pytest

os.environ["OVERLOOK_LIVE"] = "0"
from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_crowd_endpoint_shape_and_trends(client):
    data = client.get("/api/crowd?cluster=shinjuku").json()
    assert data["cluster"] == "shinjuku"
    assert data["cameras"]
    assert all(row["cluster"] == "shinjuku" for row in data["cameras"])
    for row in data["cameras"]:
        assert len(row["trend"]) == 12
        assert row["live"]["total"] == row["live"]["persons"] + row["live"]["vehicles"]
        assert row["history"]["total"] == row["history"]["persons"] + row["history"]["vehicles"]
        assert row["feed_state"] in ("LIVE", "ARCHIVE")
    assert data["totals"]["history"] >= data["totals"]["live"]


def test_crowd_all_clusters(client):
    data = client.get("/api/crowd?cluster=all").json()
    assert len(data["cameras"]) == 30
    assert data["totals"]["history"] >= 0


def test_links_endpoint_marks_archive_links(client):
    data = client.get("/api/links?cluster=times_square").json()
    assert data["counts"]["total"] >= 1
    archive = [link for link in data["links"] if link["source"] == "archive"]
    assert archive
    link = archive[0]
    assert link["label"] == "ARCHIVE"
    assert len(link["coordinates"]) >= 2
    assert len(link["nodes"]) >= 2
    assert link["distance_m"] >= 0
    assert "travel_s" in link and "dt_s" in link
    assert set(link["cameras"]) <= {"ts-dot-053e8995", "ts-dot-1927b469"}


def test_snapshot_includes_links_and_source_labels(client):
    snap = client.get("/api/tracks?cluster=shinjuku").json()
    assert "links" in snap
    track = snap["tracks"][0]
    assert track["label"] in ("LIVE", "ARCHIVE")
    assert track["source"] in ("live", "archive")
    assert "timestamp" in track and "age_s" in track


def test_live_cross_camera_link_matching(monkeypatch):
    from server.state import state

    now = time.time()
    tracks = [
        {
            "id": "live:cam-a:1",
            "entity_id": "live:cam-a:1",
            "camera_id": "cam-a",
            "camera_name": "Cam A",
            "cluster": "times_square",
            "class_name": "person",
            "confidence": 0.9,
            "lat": 40.7580,
            "lon": -73.9850,
            "started_at": now - 4,
            "duration": 4.0,
            "active": True,
            "source": "live",
        },
        {
            "id": "live:cam-b:1",
            "entity_id": "live:cam-b:1",
            "camera_id": "cam-b",
            "camera_name": "Cam B",
            "cluster": "times_square",
            "class_name": "person",
            "confidence": 0.8,
            "lat": 40.7584,
            "lon": -73.9850,
            "started_at": now - 2,
            "duration": 2.0,
            "active": True,
            "source": "live",
        },
    ]

    class FakeLive:
        enabled = True

        def snapshot(self, cluster=None):
            return [dict(t) for t in tracks]

    monkeypatch.setattr(state, "live", FakeLive())
    links = state.cross_links("times_square", now=now)
    live = [link for link in links if link["source"] == "live"]
    assert live
    link = live[0]
    assert link["label"] == "LIVE"
    assert len(link["coordinates"]) == 2
    assert link["distance_m"] > 0
    assert link["dt_s"] >= 0

