"""Unified Typed Track-Event Stream.

Every camera emits normalised records with one stable schema, regardless of which
stage produced a field:

``cam_id``, ``track_id``, ``ts``, ``class_name``, ``bbox``, ``pose``,
``siglip_vec``, ``dino_vec``, ``zone_id``, ``vlm_note``, ``confidence``.

Stage 1 (YOLO pose + ByteTrack) fills the geometry fields on every frame.
Stage 2a (SigLIP 2) fills ``siglip_vec`` once per new track. Stage 2b (DINO)
fills ``dino_vec`` once per new track. Stage 3 (Qwen3-VL) fills ``vlm_note``
only when an event is gated in. Embeddings are always L2-normalised; a missing
stage stays ``None`` so the UI/API never presents fabrication as measurement.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SCHEMA = "track-event-v1"
COCO_POSE_POINTS = 17


def l2_normalize(vec: list[float] | None) -> list[float] | None:
    if not vec:
        return None
    vals = [float(v) for v in vec]
    norm = math.sqrt(sum(v * v for v in vals))
    if not math.isfinite(norm) or norm <= 1e-9:
        return None
    return [round(v / norm, 6) for v in vals]


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    denom = math.sqrt(sum(v * v for v in a)) * math.sqrt(sum(v * v for v in b))
    return float(sum(x * y for x, y in zip(a, b)) / denom) if denom > 1e-9 else 0.0


@dataclass
class TrackEvent:
    cam_id: str
    track_id: int
    ts: float
    class_name: str
    bbox: list[float] | None = None  # [x1, y1, x2, y2] in frame pixels
    pose: list[list[float]] | None = None  # 17 x [x, y, conf]
    siglip_vec: list[float] | None = None
    dino_vec: list[float] | None = None
    zone_id: str | None = None
    vlm_note: dict[str, Any] | None = None
    confidence: float = 0.0
    frame_size: list[int] | None = None
    schema: str = SCHEMA

    def __post_init__(self) -> None:
        if not self.cam_id:
            raise ValueError("cam_id is required")
        if not self.class_name:
            raise ValueError("class_name is required")
        if self.bbox is not None and len(self.bbox) != 4:
            raise ValueError("bbox must be [x1, y1, x2, y2]")
        if self.pose is not None and len(self.pose) != COCO_POSE_POINTS:
            raise ValueError(f"pose must have {COCO_POSE_POINTS} keypoints")
        self.siglip_vec = l2_normalize(self.siglip_vec)
        self.dino_vec = l2_normalize(self.dino_vec)

    @property
    def foot(self) -> tuple[float, float] | None:
        if not self.bbox:
            return None
        x1, y1, x2, y2 = self.bbox
        return ((x1 + x2) / 2.0, y2 - max(1.0, (y2 - y1) * 0.02))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrackEvent":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class VlmTrigger:
    """Event gate for Stage 3. Qwen fires only when a rule matches."""

    min_confidence: float = 0.4
    classes: tuple[str, ...] = ("person", "car", "truck", "bus", "motorcycle")
    zone_ids: tuple[str, ...] | None = None  # None = any zone
    max_per_track: int = 1
    min_dwell_s: float = 0.0

    def __call__(
        self,
        event: TrackEvent,
        *,
        track_first_seen: float | None = None,
        prior_vlm_count: int = 0,
    ) -> bool:
        if prior_vlm_count >= self.max_per_track:
            return False
        if event.class_name not in self.classes:
            return False
        if event.confidence and event.confidence < self.min_confidence:
            return False
        if self.zone_ids is not None and event.zone_id not in self.zone_ids:
            return False
        if self.min_dwell_s > 0 and track_first_seen is not None:
            if event.ts - track_first_seen < self.min_dwell_s:
                return False
        return True


class TrackEventStream:
    """Bounded in-memory stream with an optional JSONL sink."""

    def __init__(self, max_events: int = 10000, sink: Path | str | None = None):
        self.max_events = max_events
        self.events: list[TrackEvent] = []
        self._sink = Path(sink) if sink else None
        self._vlm_counts: dict[tuple[str, int], int] = {}
        self._first_seen: dict[tuple[str, int], float] = {}

    def emit(self, event: TrackEvent) -> TrackEvent:
        key = (event.cam_id, event.track_id)
        self._first_seen.setdefault(key, event.ts)
        if event.vlm_note is not None:
            self._vlm_counts[key] = self._vlm_counts.get(key, 0) + 1
        self.events.append(event)
        if len(self.events) > self.max_events:
            self.events = self.events[-self.max_events :]
        if self._sink is not None:
            self._sink.parent.mkdir(parents=True, exist_ok=True)
            with self._sink.open("a") as fh:
                fh.write(json.dumps(event.to_dict(), separators=(",", ":")) + "\n")
        return event

    def should_trigger(
        self, trigger: VlmTrigger, cam_id: str, track_id: int, ts: float | None = None
    ) -> bool:
        key = (cam_id, track_id)
        probe = TrackEvent(
            cam_id=cam_id,
            track_id=track_id,
            ts=ts or time.time(),
            class_name="person",
        )
        return trigger(
            probe,
            track_first_seen=self._first_seen.get(key),
            prior_vlm_count=self._vlm_counts.get(key, 0),
        )

    def vlm_count(self, cam_id: str, track_id: int) -> int:
        return self._vlm_counts.get((cam_id, track_id), 0)

    def first_seen(self, cam_id: str, track_id: int) -> float | None:
        return self._first_seen.get((cam_id, track_id))

    def latest_by_track(self) -> dict[str, TrackEvent]:
        out: dict[str, TrackEvent] = {}
        for ev in self.events:
            out[f"{ev.cam_id}:{ev.track_id}"] = ev
        return out

    def search_text(self, query_vec: list[float], k: int = 10) -> list[tuple[float, TrackEvent]]:
        scored = [
            (cosine(ev.siglip_vec, query_vec), ev)
            for ev in self.events
            if ev.siglip_vec
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:k]

    def reid_matches(
        self, probe: TrackEvent, *, threshold: float = 0.5
    ) -> list[tuple[float, TrackEvent]]:
        """Cross-camera candidates from DINO vectors (SigLIP as fallback)."""
        scored: list[tuple[float, TrackEvent]] = []
        for ev in self.events:
            if ev.cam_id == probe.cam_id and ev.track_id == probe.track_id:
                continue
            sim = cosine(probe.dino_vec, ev.dino_vec)
            if ev.dino_vec is None and probe.dino_vec is None:
                sim = cosine(probe.siglip_vec, ev.siglip_vec)
            if sim >= threshold:
                scored.append((sim, ev))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored

    def to_dicts(self) -> list[dict[str, Any]]:
        return [ev.to_dict() for ev in self.events]


@dataclass
class StageTiming:
    stage: str
    ms_per_frame: float
    frames: int = 0
    total_ms: float = 0.0
