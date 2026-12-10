"""Tests for the four-model -> live SQLite/API wiring.

Offline and deterministic: mock/hash embedders and stub detections stand in
for GPU weights, mirroring the Colab fallback contract. Provenance must stay
honest — mock vectors are labelled ``mock``, never presented as measurements.
"""

from __future__ import annotations

import os

os.environ["OVERLOOK_LIVE"] = "0"

import numpy as np
import pytest

from pipeline.live_store import TrackEventStore
from pipeline.track_events import TrackEvent
from server.live import LiveDotTracker, MockEmbedder


def _event(**overrides) -> TrackEvent:
    base = dict(
        cam_id="ts-dot-053e8995",
        track_id=7,
        ts=1_700_000_100.0,
        class_name="person",
        bbox=[10.0, 20.0, 60.0, 120.0],
        pose=[[float(i), float(i * 2), 0.9] for i in range(17)],
        siglip_vec=[1.0, 0.0, 0.0],
        dino_vec=[0.0, 1.0, 0.0],
        confidence=0.87,
        frame_size=[352, 240],
    )
    base.update(overrides)
    return TrackEvent(**base)


def test_mock_embedder_is_deterministic_and_normalised():
    emb = MockEmbedder(768)
    crop = np.zeros((40, 30, 3), dtype="uint8")
    a = emb.embed_images([crop])
    b = emb.embed_images([crop])
    assert a.shape == (1, 768)
    assert np.allclose(a, b)
    assert float(np.linalg.norm(a[0])) == pytest.approx(1.0, abs=1e-5)
    other = emb.embed_images([np.ones((40, 30, 3), dtype="uint8")])
    assert not np.allclose(a, other)
    assert emb.resolved_model.startswith("mock-hash")


def test_store_roundtrip_search_and_provenance(tmp_path):
    store = TrackEventStore(tmp_path / "events.db")
    store.record(_event(track_id=1, siglip_vec=[1.0, 0.0], dino_vec=[1.0, 0.0]), provenance="mock")
    store.record(_event(track_id=2, siglip_vec=[0.0, 1.0], dino_vec=[0.9, 0.1]), provenance="real")
    assert store.count() == 2
    latest = store.latest_by_track()
    assert {row["track_id"] for row in latest} == {1, 2}
    by_track = {row["track_id"]: row for row in latest}
    assert by_track[1]["provenance"] == "mock"
    assert by_track[2]["provenance"] == "real"
    assert by_track[1]["pose"] is not None and len(by_track[1]["pose"]) == 17
    hits = store.search_text([1.0, 0.0], k=2)
    assert hits[0][1]["track_id"] == 1
    assert hits[0][0] == pytest.approx(1.0)
    assert store.health()["events"] == 2
    store.close()


def test_latest_by_track_prefers_embedded_row_over_detector_only(tmp_path):
    """A detector-only follow-up frame must not shadow the embedded detection."""
    store = TrackEventStore(tmp_path / "events.db")
    store.record(_event(track_id=1, ts=100.0), provenance="real")
    store.record(
        _event(track_id=1, ts=101.0, siglip_vec=None, dino_vec=None),
        provenance="detector-only",
    )
    latest = store.latest_by_track()
    assert len(latest) == 1
    assert latest[0]["provenance"] == "real"
    assert latest[0]["siglip_vec"] is not None
    assert latest[0]["dino_vec"] is not None
    assert latest[0]["pose"] is not None and len(latest[0]["pose"]) == 17
    store.close()


def test_live_ingest_projects_pose_and_labels_mock(monkeypatch):
    """Pose detections -> TrackEvent -> store + snapshot, provenance=mock."""
    monkeypatch.setenv("OVERLOOK_FOUR_MODEL_LIVE", "1")
    monkeypatch.setenv("OVERLOOK_FOUR_MODEL_MODE", "mock")

    from ingest.sources import load_config

    cam = next(
        c
        for c in load_config()["clusters"]["times_square"]["cameras"]
        if c["source"]["kind"] == "nyc_dot_jpeg"
    )
    tracker = LiveDotTracker()
    assert tracker.four_model_enabled is True
    assert tracker.store is not None

    class FakeDet:
        track_id = 3
        cls_name = "person"
        conf = 0.8
        xyxy = (150.0, 180.0, 210.0, 300.0)
        pose = [[float(i), float(i), 0.9] for i in range(17)]

        @property
        def foot(self):
            return (180.0, 294.0)

    from pipeline.geo import camera_from_config

    frame = np.zeros((480, 640, 3), dtype="uint8")
    tracker._ingest_pose_dets(cam, camera_from_config(cam), [FakeDet()], frame, now=1_700_000_200.0)

    # The store is the shared runtime DB, which already holds live rows for this
    # camera; scope the assertion to the detection this test just ingested.
    events = [
        e
        for e in tracker.track_events(cam_id=cam["id"])
        if e["track_id"] == FakeDet.track_id and e["ts"] == 1_700_000_200.0
    ]
    assert len(events) == 1
    ev = events[0]
    assert ev["provenance"] == "mock"
    assert ev["siglip_vec"] is not None and len(ev["siglip_vec"]) == 768
    assert ev["dino_vec"] is not None and len(ev["dino_vec"]) == 384
    assert ev["bbox"] == [150.0, 180.0, 210.0, 300.0]

    status = tracker.four_model_status()
    assert status["enabled"] is True
    assert status["provenance"] == "mock"
    tracker.store.close()


def test_four_model_endpoints_report_honest_disabled_state():
    os.environ["OVERLOOK_LIVE"] = "0"
    from fastapi.testclient import TestClient

    from server.app import app

    with TestClient(app) as client:
        status = client.get("/api/four-model/status")
        assert status.status_code == 200
        body = status.json()
        assert body["enabled"] is False
        assert body["provenance"] == "detector-only"
        events = client.get("/api/track-events")
        assert events.status_code == 200
        assert events.json()["enabled"] is False
        health = client.get("/api/health")
        assert health.status_code == 200
        assert "four_model" in health.json()["live"]
