"""On-demand GPU burst endpoint (explicit trigger only, zero passive burn).

Mount seam (CEO/Q3): add two lines to ``server/app.py`` before the static
mount::

    from .gpu_batch import router as gpu_batch_router
    app.include_router(gpu_batch_router)

This module is deliberately import-safe: importing it loads no torch, starts
no subprocess and makes no network or Colab call, so page loads at
``http://oracle:8085/``, camera browsing and ``GET /api/gpu/status`` can
never allocate a GPU (0.00 CU passive). A Colab session is created only
when a user explicitly sends ``POST /api/gpu/run-batch`` with
``{"confirm": true}``; a second concurrent POST is rejected with 409.

``GET /api/gpu/search`` is also explicit-only: it loads the SigLIP 2 text
embedder (CPU, on this host) lazily on the first query to rank the real
burst embeddings stored in ``data/track_events.db``. It never fires on page
load and never fabricates scores when the embedder is unavailable.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from envutil import env

ROOT = Path(__file__).resolve().parents[1]
BURST_DB = ROOT / "data" / "track_events.db"

router = APIRouter(prefix="/api/gpu", tags=["gpu-burst"])


class RunBatchIn(BaseModel):
    confirm: bool = False
    account: str | None = None
    gpu: str = Field(default="L4", pattern="^(L4|T4)$")
    cams: list[str] | None = None
    max_frames: int = Field(default=3, ge=1, le=12)
    skip_qwen: bool = False


_lock = threading.Lock()
_state: dict[str, Any] = {"running": None, "last_result": None}
_text_embedder: Any = None
_text_embedder_lock = threading.Lock()
# Injectable for tests; production loads cpu SigLIP 2 lazily on first query.
embedder_factory: Callable[[], Any] | None = None


def _allowed_account() -> str:
    return (env("GPU_ACCOUNT") or "default").strip() or "default"


def _run_in_thread(run_id: str, payload: RunBatchIn) -> None:
    result: dict[str, Any]
    try:
        from pipeline.gpu_burst import run_burst

        result = run_burst(
            gpu=payload.gpu,
            cams=payload.cams,
            max_frames=payload.max_frames,
            skip_qwen=payload.skip_qwen,
        )
        # The runner uploads the current working tree; ingest its results so
        # a finished burst lands in the live stores without a manual step.
        events = ROOT / "data" / "gpu_burst" / "events.json"
        if result.get("error") is None and events.exists():
            from pipeline.gpu_ingest import ingest_events

            result["ingest"] = ingest_events(events)
    except Exception as exc:  # noqa: BLE001 - surfaced in /status, never swallowed silently
        result = {"error": str(exc)[:500], "run_id": run_id}
    with _lock:
        _state["last_result"] = {"run_id": run_id, **result}
        _state["running"] = None


@router.post("/run-batch", status_code=202)
def run_batch(payload: RunBatchIn):
    """Start one on-demand GPU burst. The ONLY path that can allocate a GPU."""
    if not payload.confirm:
        raise HTTPException(
            400,
            "explicit trigger required: send {\"confirm\": true}; "
            "GPU bursts never fire automatically or on page load",
        )
    account = (payload.account or _allowed_account()).strip()
    if account != _allowed_account():
        raise HTTPException(400, f"account {account!r} not allowed for GPU bursts")
    with _lock:
        if _state["running"] is not None:
            raise HTTPException(
                409,
                f"gpu burst already running (run_id={_state['running']['run_id']})",
            )
        run_id = uuid.uuid4().hex[:12]
        _state["running"] = {
            "run_id": run_id,
            "started_at": time.time(),
            "account": account,
            "gpu": payload.gpu,
            "cams": payload.cams,
        }
    thread = threading.Thread(target=_run_in_thread, args=(run_id, payload), daemon=True)
    thread.start()
    return {
        "run_id": run_id,
        "status": "running",
        "gpu_requested": payload.gpu,
        "note": "on-demand only; session is stopped and verified in the runner finally block",
    }


@router.get("/status")
def gpu_status():
    """Passive-safe status read: no subprocess, no model load, no GPU."""
    with _lock:
        running = dict(_state["running"]) if _state["running"] else None
        last = _state["last_result"]
    return {
        "running": running is not None,
        "current": running,
        "last_result": last,
        "allowed_account": _allowed_account(),
        "passive_gpu_burn": "0 CU by construction (explicit POST only)",
    }


def _load_text_embedder():
    global _text_embedder
    with _text_embedder_lock:
        if _text_embedder is None:
            if embedder_factory is not None:
                _text_embedder = embedder_factory()
            else:
                from pipeline.four_model import Siglip2Embedder

                _text_embedder = Siglip2Embedder(device="cpu")
        return _text_embedder


def _latest_rows(db_path: Path, limit: int = 5000) -> list[dict]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT * FROM track_events
            WHERE siglip_vec_json IS NOT NULL AND provenance = 'real'
            ORDER BY ts DESC LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    finally:
        conn.close()
    # Latest embedded row per track: later detector-only frames of the same
    # track carry no vector but must not shadow the real embedding.
    out = []
    seen: set[tuple[str, int]] = set()
    for row in rows:
        key = (row["cam_id"], row["track_id"])
        if key in seen:
            continue
        seen.add(key)
        item = dict(row)
        item["siglip_vec"] = json.loads(row["siglip_vec_json"])
        out.append(item)
    return out


@router.get("/search")
def gpu_search(q: str = Query(..., min_length=2), k: int = Query(5, ge=1, le=50)):
    """Plain-English search over real burst embeddings (explicit query only)."""
    from pipeline.track_events import cosine

    rows = _latest_rows(BURST_DB)
    if not rows:
        return {
            "query": q,
            "model": None,
            "results": [],
            "count": 0,
            "note": "no real burst embeddings in track_events.db yet",
        }
    try:
        embedder = _load_text_embedder()
        qvec = [float(v) for v in embedder.embed_text(q)]
    except Exception as exc:  # noqa: BLE001 - honest failure, no fabricated scores
        raise HTTPException(503, f"text embedder unavailable: {str(exc)[:300]}") from exc
    scored = sorted(
        ((cosine(r["siglip_vec"], qvec), r) for r in rows),
        key=lambda pair: pair[0],
        reverse=True,
    )[:k]
    model = getattr(embedder, "resolved_model", None) or getattr(embedder, "model_name", None)
    return {
        "query": q,
        "model": model,
        "count": len(scored),
        "results": [
            {
                "score": round(score, 4),
                "cam_id": row["cam_id"],
                "track_id": row["track_id"],
                "class_name": row["class_name"],
                "ts": row["ts"],
                "confidence": row["confidence"],
                "provenance": row["provenance"],
                "vlm_note": json.loads(row["vlm_note_json"]) if row["vlm_note_json"] else None,
            }
            for score, row in scored
        ],
    }
