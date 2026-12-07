"""Small health model shared by both ingesters."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .sources import STATUS_PATH


@dataclass
class StreamStatus:
    camera_id: str
    kind: str
    state: str = "unknown"  # online | degraded | offline | unknown
    last_frame_at: float | None = None
    last_attempt_at: float | None = None
    frames_seen: int = 0
    segments_seen: int = 0
    consecutive_failures: int = 0
    reconnects: int = 0
    latency_ms: float | None = None
    last_error: str | None = None
    source_url: str | None = None
    extra: dict = field(default_factory=dict)

    def mark_ok(self, latency_ms: float | None = None, frames: int = 0) -> None:
        now = time.time()
        self.state = "online"
        self.last_attempt_at = now
        self.last_frame_at = now
        self.frames_seen += frames
        self.consecutive_failures = 0
        self.latency_ms = round(latency_ms, 1) if latency_ms is not None else self.latency_ms
        self.last_error = None

    def mark_error(self, error: str) -> None:
        self.state = "offline" if self.consecutive_failures >= 2 else "degraded"
        self.last_attempt_at = time.time()
        self.consecutive_failures += 1
        self.last_error = error[:400]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["last_frame_age_s"] = (
            round(time.time() - self.last_frame_at, 1) if self.last_frame_at else None
        )
        return d


class StatusRegistry:
    """Thread-safe registry that persists a compact status snapshot."""

    def __init__(self, path: Path | str = STATUS_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._items: dict[str, StreamStatus] = {}

    def get(self, camera_id: str, kind: str = "") -> StreamStatus:
        with self._lock:
            if camera_id not in self._items:
                self._items[camera_id] = StreamStatus(camera_id=camera_id, kind=kind)
            return self._items[camera_id]

    def all(self) -> list[dict]:
        with self._lock:
            return [s.to_dict() for s in self._items.values()]

    def flush(self) -> None:
        with self._lock:
            payload = {
                "updated_at": time.time(),
                "cameras": {cid: s.to_dict() for cid, s in self._items.items()},
            }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n")
        tmp.replace(self.path)
