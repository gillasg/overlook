import json
import os

import pytest

os.environ["OVERLOOK_LIVE"] = "0"
from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_health(client):
    data = client.get("/api/health").json()
    assert data["ok"] is True
    assert data["mode"] == "replay"
    assert data["tracks"] > 0
    assert data["cameras"] == 46
    assert data["clusters"] == 5
    assert data["trajectories"] >= 1


def test_clusters_and_cameras(client):
    data = client.get("/api/clusters").json()
    ids = {c["id"] for c in data["clusters"]}
    assert ids == {"shinjuku", "times_square", "shibuya", "caltrans_d12_santa_ana", "caltrans_d11_san_diego"}
    assert data["default"] == "shinjuku"

    cams = client.get("/api/cameras?cluster=times_square").json()
    assert cams["count"] == 18
    assert sum(1 for c in cams["cameras"] if c["source_kind"] == "nyc_dot_jpeg") == 14
    assert all("fov_polygon" in c and len(c["fov_polygon"]) > 4 for c in cams["cameras"])

    cal = client.get("/api/cameras?cluster=caltrans_d12_santa_ana").json()
    assert cal["count"] == 7
    assert all(c["source_kind"] == "caltrans_hls" for c in cal["cameras"])
    assert all(c["feed_verified_live"] for c in cal["cameras"])


def test_tracks_snapshot_and_detail(client):
    snap = client.get("/api/tracks?cluster=shinjuku").json()
    assert snap["mode"] == "replay"
    assert snap["tracks"]
    track = snap["tracks"][0]
    assert -90 <= track["lat"] <= 90 and -180 <= track["lon"] <= 180
    assert track["active"] in (True, False)

    detail = client.get(f"/api/tracks/{track['id']}").json()
    assert detail["id"] == track["id"]
    assert detail["observations"]
    assert detail["camera_name"]
    assert client.get("/api/tracks/does-not-exist").status_code == 404


def test_entities_and_replay(client):
    ents = client.get("/api/entities?cluster=times_square").json()
    assert ents["count"] >= 1
    replay = client.get("/api/replay?cluster=shinjuku").json()
    assert replay["tracks"]

    first_entity = ents["entities"][0]
    detail = client.get(f"/api/tracks/{first_entity['track_ids'][0]}").json()
    assert detail["entity_id"] == first_entity["entity_id"]
    assert len(detail["path"]) >= 2


def test_plain_english_search(client):
    res = client.get("/api/search", params={"q": "person in a black coat", "cluster": "shinjuku", "k": 3})
    assert res.status_code == 200
    data = res.json()
    assert data["query"] == "person in a black coat"
    assert len(data["results"]) >= 1
    assert all("score" in r and "crop" in r for r in data["results"])
    assert all(r["cluster"] == "shinjuku" for r in data["results"])


def test_websocket_stream(client):
    with client.websocket_connect("/ws/tracks?cluster=shinjuku") as ws:
        payload = json.loads(ws.receive_text())
        assert payload["cluster"] == "shinjuku"
        assert "tracks" in payload
        assert "cameras" in payload


def test_live_endpoint_is_honest(client):
    data = client.get("/api/live").json()
    assert data["ok"] is False
    assert "replay" in data and "track_stream" in data


def test_web_index_static(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "overlook" in res.text.lower()
    assert client.get("/favicon.svg").status_code == 200
