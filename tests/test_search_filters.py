import os
import time

import pytest

from server.search import filter_results, live_class_matches, source_counts

os.environ["OVERLOOK_LIVE"] = "0"
from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402

NOW = 1_000_000.0


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _results():
    return [
        {"track_id": "a", "source": "live", "timestamp": NOW - 10, "score": 0.4},
        {"track_id": "b", "source": "archive", "timestamp": NOW - 100, "score": 0.9},
        {"track_id": "c", "source": "archive", "timestamp": NOW - 10_000, "score": 0.95},
        {"track_id": "d", "source": "live", "timestamp": NOW - 400, "score": 0.8},
    ]


def test_live_only_filter():
    out = filter_results(_results(), mode="live", now=NOW, k=10)
    assert [r["track_id"] for r in out] == ["d", "a"]
    assert all(r["label"] == "LIVE" and r["live"] for r in out)


def test_historical_filter():
    out = filter_results(_results(), mode="historical", now=NOW, k=10)
    assert [r["track_id"] for r in out] == ["c", "b"]
    assert all(r["label"] == "ARCHIVE" and not r["live"] for r in out)


def test_time_window_filter():
    out = filter_results(_results(), window="5m", now=NOW, k=10)
    assert {r["track_id"] for r in out} == {"a", "b"}
    assert all(r["age_s"] <= 300 for r in out)
    assert len(filter_results(_results(), window="all", now=NOW, k=10)) == 4


def test_sort_modes():
    assert [r["track_id"] for r in filter_results(_results(), sort="relevance", now=NOW, k=10)] == [
        "c",
        "b",
        "d",
        "a",
    ]
    assert [r["track_id"] for r in filter_results(_results(), sort="live", now=NOW, k=10)] == [
        "d",
        "a",
        "c",
        "b",
    ]
    assert [r["track_id"] for r in filter_results(_results(), sort="recent", now=NOW, k=10)] == [
        "a",
        "b",
        "d",
        "c",
    ]


def test_live_keyword_matching():
    assert live_class_matches("person in a black coat", "person")
    assert live_class_matches("yellow cab", "car")
    assert live_class_matches("white delivery truck", "truck")
    assert not live_class_matches("yellow cab", "person")
    assert not live_class_matches("", "car")


def test_source_counts():
    assert source_counts(_results()) == {"live": 2, "archive": 2, "total": 4}


def test_search_endpoint_echoes_filters_and_labels(client):
    res = client.get(
        "/api/search",
        params={"q": "yellow cab", "cluster": "times_square", "k": 5, "mode": "historical", "window": "all", "sort": "recent"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] == "historical"
    assert data["window"] == "all"
    assert data["sort"] == "recent"
    assert data["results"]
    assert all(r["label"] == "ARCHIVE" and not r["live"] for r in data["results"])
    stamps = [r["timestamp"] for r in data["results"]]
    assert stamps == sorted(stamps, reverse=True)
    assert all("age_s" in r and "camera_name" in r for r in data["results"])
    assert data["counts"]["archive"] >= len(data["results"])


def test_search_live_only_is_empty_without_live_overlay(client):
    data = client.get("/api/search", params={"q": "person", "mode": "live", "window": "all"}).json()
    assert data["mode"] == "live"
    assert data["results"] == []
    assert data["counts"]["live"] == 0


def test_search_short_window_excludes_old_archive(client):
    data = client.get(
        "/api/search",
        params={"q": "person", "mode": "historical", "window": "5m", "sort": "relevance"},
    ).json()
    assert data["results"] == []
    assert data["counts"]["total"] == 0


def test_search_rejects_unknown_mode(client):
    assert client.get("/api/search", params={"q": "person", "mode": "nope"}).status_code == 422


class _FakeLive:
    def __init__(self, tracks):
        self._tracks = tracks
        self.enabled = True

    def snapshot(self, cluster=None):
        if cluster in (None, "all", "times_square"):
            return [dict(t) for t in self._tracks]
        return []


def test_state_search_returns_and_sorts_live_results(monkeypatch):
    from server.state import state

    now = time.time()
    tracks = [
        {
            "id": "live:cam-a:1",
            "entity_id": "live:cam-a:1",
            "camera_id": "cam-a",
            "camera_name": "Cam A",
            "cluster": "times_square",
            "class_name": "car",
            "confidence": 0.9,
            "t": 4.2,
            "started_at": now - 12,
            "lat": 40.758,
            "lon": -73.985,
            "duration": 12.0,
            "active": True,
            "source": "live",
            "bbox": [10, 10, 40, 40],
            "frame_size": [352, 240],
        }
    ]
    monkeypatch.setattr(state, "live", _FakeLive(tracks))
    data = state.search("yellow cab", cluster="times_square", mode="live", window="all", sort="live")
    assert data["results"]
    result = data["results"][0]
    assert result["source"] == "live" and result["label"] == "LIVE"
    assert result["camera_name"] == "Cam A"
    assert result["age_s"] <= 20
    assert data["counts"]["live"] == 1 and data["counts"]["archive"] == 0

    historical = state.search("yellow cab", cluster="times_square", mode="historical", window="all")
    assert all(r["source"] == "archive" for r in historical["results"])

