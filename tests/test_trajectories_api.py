import os

import pytest

os.environ["OVERLOOK_LIVE"] = "0"
from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_trajectories_endpoint_shape(client):
    data = client.get("/api/trajectories").json()
    assert data["source"] == "all"
    assert data["trajectories"]
    assert data["counts"]["total"] == len(data["trajectories"])
    assert data["counts"]["archive"] >= 1
    trajectory = data["trajectories"][0]
    assert trajectory["entity_id"].startswith("T")
    assert len(trajectory["track_ids"]) >= 2
    assert len(trajectory["nodes"]) == len(trajectory["track_ids"])
    assert len(trajectory["handoffs"]) == len(trajectory["nodes"]) - 1
    assert len(trajectory["coordinates"]) >= 2
    assert trajectory["label"] == "ARCHIVE"
    assert trajectory["source"] == "archive"
    for node in trajectory["nodes"]:
        assert -90 <= node["lat"] <= 90
        assert -180 <= node["lon"] <= 180
        assert node["camera_name"]
    for handoff in trajectory["handoffs"]:
        assert "from_camera_name" in handoff and "to_camera_name" in handoff
        assert handoff["distance_m"] >= 0


def test_trajectories_cluster_and_source_filters(client):
    data = client.get("/api/trajectories?cluster=shibuya").json()
    assert all(t["cluster"] == "shibuya" for t in data["trajectories"])
    archive = client.get("/api/trajectories?source=archive").json()
    assert all(t["source"] == "archive" for t in archive["trajectories"])
    live = client.get("/api/trajectories?source=live").json()
    assert live["trajectories"] == []


def test_snapshot_embeds_trajectories(client):
    snap = client.get("/api/tracks?cluster=shinjuku").json()
    assert "trajectories" in snap
    assert snap["stats"]["trajectories"] == len(snap["trajectories"])
    assert snap["stats"]["live_trajectories"] == 0
    for trajectory in snap["trajectories"]:
        assert trajectory["cluster"] == "shinjuku"


def test_anomalies_endpoint_is_live_only(client):
    data = client.get("/api/anomalies").json()
    assert data["live_only"] is True
    assert data["enabled"] is False
    assert data["anomalies"] == []
    assert data["window"] >= 1
    assert data["min_samples"] >= 1


def test_search_returns_highlights_and_reasons(client):
    data = client.get(
        "/api/search", params={"q": "person with backpack", "cluster": "shinjuku", "k": 4}
    ).json()
    assert data["parsed"]["classes"] == ["person"]
    assert data["parsed"]["accessories"] == ["backpack"]
    for result in data["results"]:
        assert result["class_name"] == "person"
        assert result["match_reasons"]
        assert "appearance" in result
    assert len(data["highlights"]) == len(data["results"])
    assert all(-180 <= h["lon"] <= 180 and -90 <= h["lat"] <= 90 for h in data["highlights"])


def test_stats_endpoint_reports_phase3_counts(client):
    data = client.get("/api/stats").json()
    assert data["health"]["phase"] == 3
    assert data["health"]["trajectories"] >= 1
    assert data["trajectories"] >= 1
    assert isinstance(data["anomalies"], list)
