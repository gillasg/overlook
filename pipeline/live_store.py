"""SQLite sink for live TrackEvents (four-model wiring).

The 4-model pipeline emits ``TrackEvent`` records; this store persists them
so the live API can serve real per-camera detections (pose, embeddings,
VLM notes) instead of only replay/sample tracks. Provenance is stored per
event (``real`` | ``mock`` | ``detector-only``) and surfaced verbatim by the
API — mock embeddings are never presented as measurements.

Off by default: the server only opens the store when
``OVERLOOK_FOUR_MODEL_LIVE=1``. The store itself never networks and never
loads model weights.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .track_events import TrackEvent, cosine

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS track_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cam_id TEXT NOT NULL,
    track_id INTEGER NOT NULL,
    ts REAL NOT NULL,
    class_name TEXT NOT NULL,
    bbox_json TEXT,
    pose_json TEXT,
    siglip_vec_json TEXT,
    dino_vec_json TEXT,
    zone_id TEXT,
    vlm_note_json TEXT,
    confidence REAL NOT NULL DEFAULT 0,
    frame_size_json TEXT,
    schema TEXT NOT NULL,
    provenance TEXT NOT NULL DEFAULT 'real',
    recorded_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_track_events_cam_track_ts
    ON track_events (cam_id, track_id, ts);
CREATE INDEX IF NOT EXISTS idx_track_events_ts ON track_events (ts DESC);
"""


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(value, separators=(",", ":"))


def _load(raw: str | None) -> Any:
    return None if raw is None else json.loads(raw)


class TrackEventStore:
    """Thread-safe SQLite store for live TrackEvents."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def record(self, event: TrackEvent, provenance: str = "real") -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO track_events (
                    cam_id, track_id, ts, class_name, bbox_json, pose_json,
                    siglip_vec_json, dino_vec_json, zone_id, vlm_note_json,
                    confidence, frame_size_json, schema, provenance, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.cam_id,
                    event.track_id,
                    float(event.ts),
                    event.class_name,
                    _dump(event.bbox),
                    _dump(event.pose),
                    _dump(event.siglip_vec),
                    _dump(event.dino_vec),
                    event.zone_id,
                    _dump(event.vlm_note),
                    float(event.confidence),
                    _dump(event.frame_size),
                    event.schema,
                    provenance,
                    time.time(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "cam_id": row["cam_id"],
            "track_id": row["track_id"],
            "ts": row["ts"],
            "class_name": row["class_name"],
            "bbox": _load(row["bbox_json"]),
            "pose": _load(row["pose_json"]),
            "siglip_vec": _load(row["siglip_vec_json"]),
            "dino_vec": _load(row["dino_vec_json"]),
            "zone_id": row["zone_id"],
            "vlm_note": _load(row["vlm_note_json"]),
            "confidence": row["confidence"],
            "frame_size": _load(row["frame_size_json"]),
            "schema": row["schema"],
            "provenance": row["provenance"],
            "recorded_at": row["recorded_at"],
        }

    def latest_by_track(self, cam_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        # Latest *embedded* row per track when one exists: later detector-only
        # follow-up frames of the same track carry no SigLIP/DINO/VLM vectors
        # and must not shadow the real detection (same dedupe as the GPU
        # burst search in server/gpu_batch.py).
        sql = """
            SELECT * FROM track_events
            WHERE id IN (
                SELECT COALESCE(
                    (SELECT MAX(id) FROM track_events emb
                     WHERE emb.cam_id = t.cam_id AND emb.track_id = t.track_id
                       AND emb.siglip_vec_json IS NOT NULL),
                    MAX(t.id)
                )
                FROM track_events t GROUP BY t.cam_id, t.track_id
            )
        """
        params: list[Any] = []
        if cam_id:
            sql += " AND cam_id = ?"
            params.append(cam_id)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def recent(self, cam_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM track_events"
        params: list[Any] = []
        if cam_id:
            sql += " WHERE cam_id = ?"
            params.append(cam_id)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def search_text(self, query_vec: list[float], k: int = 10) -> list[tuple[float, dict[str, Any]]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM track_events WHERE siglip_vec_json IS NOT NULL ORDER BY ts DESC LIMIT 5000"
            ).fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            item = self._row_to_dict(row)
            scored.append((cosine(item["siglip_vec"], query_vec), item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:k]

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM track_events").fetchone()
        return int(row["n"]) if row else 0

    def health(self) -> dict[str, Any]:
        return {"db_path": str(self.db_path), "events": self.count()}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
