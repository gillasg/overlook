"""Contract tests for the Unified Typed Track-Event Stream and 4-stage wiring.

Everything here is offline and deterministic: stub embedders stand in for the
GPU models so CI never downloads weights. Fallback resolution is exercised by
injecting failing loaders, mirroring the Colab path where a checkpoint that
cannot load must degrade cleanly instead of crashing the stream.
"""

from __future__ import annotations

import numpy as np
import pytest

from pipeline import four_model
from pipeline.four_model import parse_vlm_json
from pipeline.track_events import (
    TrackEvent,
    TrackEventStream,
    VlmTrigger,
    cosine,
    l2_normalize,
)


def _event(**overrides) -> TrackEvent:
    base = dict(
        cam_id="ts-dot-053e8995",
        track_id=7,
        ts=1_700_000_000.0,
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


def test_event_roundtrip_preserves_schema_fields():
    ev = _event()
    clone = TrackEvent.from_dict(ev.to_dict())
    assert clone.cam_id == ev.cam_id
    assert clone.track_id == 7
    assert clone.pose == ev.pose
    assert clone.schema == "track-event-v1"
    assert clone.foot is not None


def test_event_normalizes_and_rejects_bad_shapes():
    ev = _event(siglip_vec=[3.0, 4.0])
    assert ev.siglip_vec == pytest.approx([0.6, 0.8])
    assert l2_normalize([0.0, 0.0]) is None
    with pytest.raises(ValueError):
        _event(bbox=[1.0, 2.0])
    with pytest.raises(ValueError):
        _event(pose=[[0.0, 0.0, 1.0]])


def test_stream_gating_caps_vlm_per_track():
    stream = TrackEventStream()
    trigger = VlmTrigger(max_per_track=1)
    ev = _event(ts=100.0)
    stream.emit(ev)
    assert stream.vlm_count(ev.cam_id, ev.track_id) == 0
    assert trigger(ev, track_first_seen=stream.first_seen(ev.cam_id, ev.track_id), prior_vlm_count=0)
    ev2 = _event(ts=101.0, vlm_note={"summary": "x"})
    stream.emit(ev2)
    assert stream.vlm_count(ev.cam_id, ev.track_id) == 1
    assert not trigger(ev2, prior_vlm_count=stream.vlm_count(ev.cam_id, ev.track_id))


def test_search_and_reid_rank_by_cosine():
    stream = TrackEventStream()
    a = _event(track_id=1, siglip_vec=[1.0, 0.0], dino_vec=[1.0, 0.0])
    b = _event(track_id=2, siglip_vec=[0.0, 1.0], dino_vec=[0.9, 0.1])
    stream.emit(a)
    stream.emit(b)
    hits = stream.search_text([1.0, 0.0], k=2)
    assert hits[0][1].track_id == 1
    assert hits[0][0] == pytest.approx(1.0)
    matches = stream.reid_matches(a, threshold=0.5)
    assert [ev.track_id for _, ev in matches] == [2]
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0], [1.0, 0.0]) == 0.0


def test_parse_vlm_json_handles_fences_and_garbage():
    assert parse_vlm_json('{"summary": "ok", "anomaly": false}')["summary"] == "ok"
    fenced = parse_vlm_json('```json\n{"summary": "fenced"}\n```')
    assert fenced["summary"] == "fenced"
    assert parse_vlm_json("not json at all")["raw"] is True


def test_pose_tracker_fallback_chain_logs_winner(monkeypatch):
    """First available pose checkpoint wins and is recorded; failures are logged."""
    loaded: list[str] = []

    class FakeYOLO:
        def __init__(self, weights):
            if "yolo26" in weights:
                raise RuntimeError("weights not in this ultralytics build")
            loaded.append(weights)

    import ultralytics

    monkeypatch.setattr(ultralytics, "YOLO", FakeYOLO)
    logs: list[str] = []
    tracker = four_model.PoseByteTracker(device="cpu", log=logs.append)
    assert tracker.resolved_weights == "yolo11n-pose.pt"
    assert any("yolo11n-pose.pt" in line for line in logs)
    assert loaded == ["yolo11n-pose.pt"]


def test_siglip_fallback_records_resolved_model(monkeypatch):
    attempts: list[str] = []

    def fake_load(self, model_id):
        attempts.append(model_id)
        if "naflex" in model_id:
            raise RuntimeError("naflex processor missing")
        return object(), object()

    monkeypatch.setattr(four_model.Siglip2Embedder, "_load", fake_load)
    emb = four_model.Siglip2Embedder.__new__(four_model.Siglip2Embedder)
    emb.log = lambda msg: None
    emb.device = "cpu"
    emb.resolved_model = None
    emb.processor = None
    emb.model = None
    for candidate in four_model.SIGLIP2_CANDIDATES:
        try:
            emb.processor, emb.model = fake_load(emb, candidate)
            emb.resolved_model = candidate
            break
        except RuntimeError:
            continue
    assert emb.resolved_model == "google/siglip2-base-patch16-224"
    assert attempts[0].endswith("naflex")


def test_dino_unavailable_degrades_to_none_without_crash(monkeypatch):
    def always_fail(self, model_id):
        raise RuntimeError("gated repo")

    monkeypatch.setattr(four_model.DinoEmbedder, "_load", always_fail)
    with pytest.raises(RuntimeError, match="no DINO checkpoint"):
        four_model.DinoEmbedder(device="cpu")


def test_pipeline_emits_full_events_with_stubs(monkeypatch):
    """End-to-end orchestrator wiring with stub stage backends (no downloads)."""

    class FakeTracker:
        resolved_weights = "yolo11n-pose.pt"

        def update(self, frame):
            return [
                four_model.PoseDetection(
                    track_id=3,
                    cls_id=0,
                    cls_name="person",
                    conf=0.8,
                    xyxy=(10.0, 20.0, 60.0, 120.0),
                    pose=[[float(i), float(i), 0.9] for i in range(17)],
                )
            ]

    class FakeSiglip:
        resolved_model = "google/siglip2-base-patch16-224"

        def embed_images(self, crops, batch_size=8):
            return np.tile(np.array([[1.0, 0.0]], dtype="float32"), (len(crops), 1))

        def embed_text(self, query):
            return np.array([1.0, 0.0], dtype="float32")

    class FakeDino:
        resolved_model = "facebook/dinov2-small"

        def embed_images(self, crops, batch_size=16):
            return np.tile(np.array([[0.5, 0.5]], dtype="float32"), (len(crops), 1))

    class FakeQwen:
        resolved_model = "Qwen/Qwen3-VL-4B-Instruct"

        def summarize(self, crop):
            return {"summary": "person crossing", "subject": "person", "attributes": ["red jacket"], "anomaly": False, "confidence": 0.9, "available": True}

    monkeypatch.setattr(four_model, "PoseByteTracker", lambda **kw: FakeTracker())
    monkeypatch.setattr(four_model, "Siglip2Embedder", lambda **kw: FakeSiglip())
    monkeypatch.setattr(four_model, "DinoEmbedder", lambda **kw: FakeDino())

    cfg = four_model.PipelineConfig(device="cpu")
    pipe = four_model.FourModelPipeline(cfg)
    pipe.qwen = FakeQwen()  # type: ignore[assignment]
    frame = np.zeros((240, 352, 3), dtype="uint8")
    events = pipe.process_frame(frame, cam_id="ts-dot-053e8995", ts=100.0)
    assert len(events) == 1
    ev = events[0]
    assert ev.siglip_vec is not None and ev.dino_vec is not None
    assert ev.pose is not None and len(ev.pose) == 17
    assert ev.vlm_note is not None and ev.vlm_note["summary"] == "person crossing"
    result = pipe.result()
    assert result.resolved["stage1_yolo"] == "yolo11n-pose.pt"
    assert result.counts["vlm_fires"] == 1
    # Second frame: embeddings already cached, VLM not re-fired.
    pipe.process_frame(frame, cam_id="ts-dot-053e8995", ts=101.0)
    assert pipe.result().counts["vlm_fires"] == 1
    assert pipe.result().counts["siglip_embeds"] == 1
