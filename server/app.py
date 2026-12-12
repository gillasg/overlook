"""FastAPI app: REST + WebSocket + static radar."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ingest.sources import ROOT
from pipeline.gemini_decision import GeminiDecisionClient, anomaly_prompt

from . import frames
from .alerts import alerts
from . import indoor as indoor_mod
from .indoor import load_indoor_payload
from .gpu_batch import router as gpu_batch_router
from .state import state
from .views import byo, camera_timeline, overview

WEB_DIR = ROOT / "web"
DATA_DIR = ROOT / "data"
CROPS_DIR = DATA_DIR / "crops"
# A filtered camera set at or below this size is returned whole (the palette and
# small config clusters keep their old response shape). Above it the endpoint
# pages, because ~19.6k full camera records would be ~17 MB and seconds of work.
CAMERAS_PAGE_SIZE = 1000
CAMERAS_MAX_LIMIT = 5000
triage_client = GeminiDecisionClient()


@asynccontextmanager
async def lifespan(app: FastAPI):
    CROPS_DIR.mkdir(parents=True, exist_ok=True)
    state.load()
    state.start_live()
    yield
    state.stop_live()


app = FastAPI(
    title="Overlook API",
    description="Public CCTV spatial engine: live street feeds, cross-camera tracks, plain-English search.",
    version="0.3.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
# On-demand GPU burst (explicit POST only; see server/gpu_batch.py).
app.include_router(gpu_batch_router)


class AlertRuleIn(BaseModel):
    name: str = "Custom rule"
    type: Literal["crowd_threshold", "query_match", "dwell"] = "crowd_threshold"
    enabled: bool = True
    threshold: int = Field(3, ge=1, le=1000)
    class_name: str = "any"
    camera_id: str = "all"
    query: str | None = None
    cooldown_s: int = Field(30, ge=0, le=3600)
    window_start: str | None = None
    window_end: str | None = None


class AlertRulePatch(BaseModel):
    name: str | None = None
    type: Literal["crowd_threshold", "query_match", "dwell"] | None = None
    enabled: bool | None = None
    threshold: int | None = Field(None, ge=1, le=1000)
    class_name: str | None = None
    camera_id: str | None = None
    query: str | None = None
    cooldown_s: int | None = Field(None, ge=0, le=3600)
    window_start: str | None = None
    window_end: str | None = None


class ByoCameraIn(BaseModel):
    name: str = Field("My camera", max_length=80)
    url: str = Field(..., min_length=8, max_length=500)
    lat: float
    lon: float
    heading_deg: float = 0.0


class TriageIn(BaseModel):
    text: str = ""
    watchlist: str | None = None
    anomaly: dict | None = None
    camera_id: str | None = None


@app.get("/api/health")
def health():
    return state.health()


@app.get("/api/indoor")
def indoor_replay():
    """Indoor metre-space replay payload for the Security console.

    Reads ``data/indoor_demo/indoor.json`` when present (the real replay
    artifact), otherwise the bundled synthetic demo under ``web/``.
    """
    return load_indoor_payload(DATA_DIR / "indoor_demo" / "indoor.json", WEB_DIR / "indoor-demo.json")


def _indoor_payload_now():
    return load_indoor_payload(DATA_DIR / "indoor_demo" / "indoor.json", WEB_DIR / "indoor-demo.json")


@app.get("/api/indoor/sites")
def indoor_sites_view():
    """Calibrated indoor sites (metre floor plans) alongside the outdoor map."""
    return indoor_mod.indoor_sites(_indoor_payload_now())


@app.get("/api/indoor/plan")
def indoor_plan_alias():
    """Floor plan alias: cameras (metre x/y, FOV cones) and zone polygons."""
    return indoor_mod.indoor_plan(_indoor_payload_now())


@app.get("/api/indoor/people")
def indoor_people_view(at_s: float = Query(0.0, ge=0)):
    """Interpolated people positions (x_m/y_m) at a replay time in seconds."""
    return indoor_mod.indoor_people(_indoor_payload_now(), at_s)


@app.get("/api/indoor/zone-counts")
def indoor_zone_counts_view(at_s: float = Query(0.0, ge=0)):
    """Per-zone headcount at a replay time; unmeasured zones are null."""
    return indoor_mod.indoor_zone_counts_at(_indoor_payload_now(), at_s)


@app.get("/api/indoor/ops-report")
def indoor_ops_report_view(
    window_start_s: float = Query(0.0, ge=0),
    window_minutes: float = Query(15.0, gt=0, le=1440),
    bucket_s: float = Query(60.0, gt=0, le=3600),
):
    """15-minute ops report: headcounts per zone over time, entries/exits,
    peak occupancy and camera up/down. Unmeasured zones stay null."""
    return indoor_mod.indoor_ops_report(
        _indoor_payload_now(),
        window_start_s=window_start_s,
        window_minutes=window_minutes,
        bucket_s=bucket_s,
    )


@app.get("/api/indoor/thumbnail/{camera_id}")
def indoor_thumbnail(camera_id: str):
    """Blurred replay thumbnail for one indoor camera (404 when none exists)."""
    site_id = (_indoor_payload_now().get("site") or {}).get("id") or "wildtrack_plaza"
    safe_cam = "".join(ch for ch in camera_id if ch.isalnum() or ch in "-_")
    safe_site = "".join(ch for ch in str(site_id) if ch.isalnum() or ch in "-_")
    path = DATA_DIR / "indoor_demo" / "thumbnails" / safe_site / f"{safe_cam}.jpg"
    if not path.exists():
        raise HTTPException(404, f"no thumbnail for camera {camera_id}")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/clusters")
def clusters():
    return {"clusters": state.clusters_public(), "default": state.config.get("search", {}).get("default_cluster", "shinjuku")}


def _parse_bbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    try:
        min_lon, min_lat, max_lon, max_lat = (float(part) for part in raw.split(","))
    except ValueError:
        raise HTTPException(400, "bbox must be 'min_lon,min_lat,max_lon,max_lat'") from None
    if min_lon > max_lon or min_lat > max_lat:
        raise HTTPException(400, "bbox min must be <= max")
    return min_lon, min_lat, max_lon, max_lat


def _in_bbox(cam: dict, bbox: tuple[float, float, float, float]) -> bool:
    lat, lon = cam.get("lat"), cam.get("lon")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return False
    min_lon, min_lat, max_lon, max_lat = bbox
    return min_lon <= float(lon) <= max_lon and min_lat <= float(lat) <= max_lat


def _paginate(selected: list[dict], limit: int | None, offset: int) -> tuple[list[dict], dict]:
    total = len(selected)
    if limit is not None:
        page_size = limit
    elif total > CAMERAS_PAGE_SIZE:
        page_size = CAMERAS_PAGE_SIZE
    else:
        page_size = None
    if page_size is None:
        page = selected[offset:]
    else:
        page = selected[offset : offset + page_size]
    truncated = offset + len(page) < total
    return page, {
        "total": total,
        "offset": offset,
        "limit": page_size,
        "truncated": truncated,
        "next_offset": offset + len(page) if truncated else None,
    }


@app.get("/api/clusters/{cluster_id}")
def cluster(
    cluster_id: str,
    limit: int | None = Query(None, ge=1, le=CAMERAS_MAX_LIMIT),
    offset: int = Query(0, ge=0),
):
    meta = state.cluster_meta.get(cluster_id)
    if not meta:
        raise HTTPException(404, f"unknown cluster {cluster_id}")
    selected = sorted(
        (c for c in state.cameras.values() if c["cluster"] == cluster_id),
        key=lambda c: str(c["id"]),
    )
    page, page_meta = _paginate(selected, limit, offset)
    cams = [state.camera_public(c) for c in page]
    stats = state.replay.get("clusters", {}).get(cluster_id, {})
    payload = {**meta, **stats, "cameras": cams, **page_meta}
    payload["camera_total"] = page_meta["total"]
    return payload


@app.get("/api/cameras")
def cameras(
    cluster: str | None = None,
    q: str | None = None,
    limit: int | None = Query(None, ge=1, le=CAMERAS_MAX_LIMIT),
    offset: int = Query(0, ge=0),
    bbox: str | None = Query(None, description="min_lon,min_lat,max_lon,max_lat viewport filter"),
    map_only: bool = Query(False, description="only cameras with coordinates"),
):
    selected = [
        c
        for c in state.cameras.values()
        if cluster in (None, "all") or c["cluster"] == cluster
    ]
    needle = (q or "").strip().lower()
    if needle:
        selected = [
            c
            for c in selected
            if needle
            in " ".join(
                str(c.get(key) or "") for key in ("id", "name", "city", "cluster", "operator")
            ).lower()
        ]
    parsed_bbox = _parse_bbox(bbox)
    if parsed_bbox:
        selected = [c for c in selected if _in_bbox(c, parsed_bbox)]
    if map_only:
        selected = [c for c in selected if _in_bbox(c, (-180.0, -90.0, 180.0, 90.0))]
    selected.sort(key=lambda c: str(c["id"]))
    page, page_meta = _paginate(selected, limit, offset)
    items = [state.camera_public(c) for c in page]
    return {
        "cameras": items,
        "count": len(items),
        "total": page_meta["total"],
        "offset": page_meta["offset"],
        "limit": page_meta["limit"],
        "truncated": page_meta["truncated"],
        "next_offset": page_meta["next_offset"],
    }


@app.get("/api/overview")
def overview_view():
    return overview(state)


@app.get("/api/byo")
def byo_list():
    items = byo.list()
    return {"cameras": items, "count": len(items), "ingest": "local pipeline only; the server never connects to these URLs"}


@app.post("/api/byo")
def byo_add(payload: ByoCameraIn):
    try:
        return byo.add(**payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/byo/{cam_id}")
def byo_delete(cam_id: str):
    if not byo.delete(cam_id):
        raise HTTPException(404, f"unknown BYO camera {cam_id}")
    return {"deleted": cam_id}


@app.get("/api/cameras/{camera_id}/timeline")
def camera_timeline_view(camera_id: str, limit: int = Query(120, ge=1, le=500)):
    payload = camera_timeline(state, camera_id, limit=limit)
    if payload is None:
        raise HTTPException(404, f"unknown camera {camera_id}")
    return payload


@app.get("/api/cameras/{camera_id}")
def camera(camera_id: str):
    cam = state.cameras.get(camera_id)
    if not cam:
        raise HTTPException(404, f"unknown camera {camera_id}")
    return state.camera_public(cam)


@app.get("/api/cameras/{camera_id}/frame")
def camera_frame(
    camera_id: str,
    index: int | None = Query(None, ge=0),
    annotate: bool = False,
):
    cam = state.cameras.get(camera_id)
    if not cam:
        raise HTTPException(404, f"unknown camera {camera_id}")
    selection = state.frame_for(camera_id, index=index)
    if not selection:
        raise HTTPException(404, f"no cached frame for camera {camera_id}")
    data = selection.data
    badge = "LIVE" if selection.source in ("live", "snapshot") else "ARCHIVE"
    public = state.camera_public(cam)
    if annotate:
        snap = state.snapshot(cam["cluster"])
        detections = [
            {
                "track_id": t["id"],
                "class_name": t["class_name"],
                "confidence": t["confidence"],
                "bbox": t.get("bbox"),
                "frame_size": t.get("frame_size"),
                "source": t["source"],
            }
            for t in snap["tracks"]
            if t["camera_id"] == camera_id and t.get("bbox") and (t["is_live"] or t["active"])
        ]
        data = frames.annotate_jpeg(
            data,
            camera_id=camera_id,
            camera_name=cam["name"],
            badge=badge,
            resolution=f"{selection.width}x{selection.height}" if selection.width else (public.get("resolution") or ""),
            fps=public.get("fps"),
            latency_ms=public.get("latency_ms"),
            age_s=selection.age_s,
            detections=detections,
        )
    headers = {
        "Cache-Control": "no-store, max-age=0",
        "X-Camera-Id": camera_id,
        "X-Frame-Source": selection.source,
        "X-Feed-State": badge,
        "X-Frame-Index": str(selection.index),
        "X-Frame-Count": str(selection.count),
        "X-Frame-Age-S": "" if selection.age_s is None else str(selection.age_s),
        "X-Frame-Fetched-At": "" if selection.fetched_at is None else str(selection.fetched_at),
        "X-Frame-Width": str(selection.width),
        "X-Frame-Height": str(selection.height),
    }
    return Response(content=data, media_type="image/jpeg", headers=headers)


@app.get("/api/cameras/{camera_id}/telemetry")
def camera_telemetry(camera_id: str):
    payload = state.camera_telemetry(camera_id)
    if not payload:
        raise HTTPException(404, f"unknown camera {camera_id}")
    return payload


@app.get("/api/crowd")
def crowd(cluster: str | None = None):
    return state.crowd(cluster)


@app.get("/api/links")
def links(cluster: str | None = None):
    items = state.cross_links(cluster)
    return {
        "generated_at": time.time(),
        "links": items,
        "counts": {
            "live": sum(1 for link in items if link["source"] == "live"),
            "archive": sum(1 for link in items if link["source"] == "archive"),
            "total": len(items),
        },
    }


@app.get("/api/tracks")
def tracks(cluster: str | None = None, active_only: bool = False):
    snap = state.snapshot(cluster)
    if active_only:
        snap["tracks"] = [t for t in snap["tracks"] if t["active"]]
    return snap


@app.get("/api/trajectories")
def trajectories(
    cluster: str | None = None,
    source: Literal["all", "live", "archive"] = "all",
):
    return state.trajectories_public(cluster, source=source)


@app.get("/api/anomalies")
def anomalies(cluster: str | None = None):
    return state.anomalies_snapshot(cluster)


@app.post("/api/triage")
def triage(payload: TriageIn):
    status = triage_client.status()
    if not triage_client.enabled:
        return {"ok": False, "skipped": True, **status}
    anomaly = payload.anomaly or {
        "camera_id": payload.camera_id or "unknown",
        "kind": "watchlist",
        "count": None,
        "mean": None,
        "std": None,
        "z": None,
        "samples": None,
    }
    prompt = anomaly_prompt(anomaly, payload.watchlist) if not payload.text else payload.text
    return triage_client.triage(prompt, context={"camera_id": payload.camera_id})


@app.get("/api/tracks/{track_id}")
def track(track_id: str):
    detail = state.track_detail(track_id)
    if not detail:
        raise HTTPException(404, f"unknown track {track_id}")
    return detail


@app.get("/api/entities")
def entities(cluster: str | None = None):
    items = [
        e
        for e in state.entities.values()
        if cluster in (None, "all")
        or any(t["cluster"] == cluster for t in state.tracks if t["id"] in e["track_ids"])
    ]
    return {"entities": items, "count": len(items)}


@app.get("/api/entities/{entity_id}")
def entity(entity_id: str):
    ent = state.entities.get(entity_id)
    if not ent:
        raise HTTPException(404, f"unknown entity {entity_id}")
    paths = [state.track_detail(tid) for tid in ent["track_ids"]]
    return {**ent, "tracks": [p for p in paths if p]}


@app.get("/api/search")
def search(
    q: str = Query(..., min_length=2, description="plain-English street query"),
    cluster: str | None = None,
    k: int = Query(10, ge=1, le=50),
    mode: Literal["all", "live", "historical"] = "all",
    window: Literal["5m", "1h", "24h", "all"] = "all",
    sort: Literal["relevance", "live", "recent"] = "relevance",
):
    return state.search(q, k=k, cluster=cluster, mode=mode, window=window, sort=sort)


@app.get("/api/replay")
def replay(cluster: str | None = None):
    tracks = state.cluster_tracks(cluster)
    entities = [
        e
        for e in state.entities.values()
        if cluster in (None, "all")
        or any(t["cluster"] == cluster for t in tracks if t["id"] in e["track_ids"])
    ]
    return {
        "mode": "replay",
        "generated_at": state.replay.get("generated_at"),
        "clusters": state.cluster_meta,
        "tracks": tracks,
        "entities": entities,
    }


@app.get("/api/stats")
def stats():
    snap = state.snapshot(None)
    return {
        "health": state.health(),
        "stats": snap["stats"],
        "clusters": state.clusters_public(),
        "camera_online": sum(1 for c in state.cameras.values() if c.get("online")),
        "camera_total": len(state.cameras),
        "live_links": sum(1 for link in snap["links"] if link["source"] == "live"),
        "trajectories": snap["stats"].get("trajectories", 0),
        "anomalies": state.anomalies_snapshot(None)["anomalies"],
    }


@app.get("/api/alerts")
def alerts_snapshot():
    payload = alerts.snapshot()
    payload["evaluated_at"] = None
    return payload


@app.get("/api/alerts/events")
def alert_events(limit: int = Query(40, ge=1, le=120)):
    return {"events": list(alerts.events)[:limit], "count": len(alerts.events)}


@app.post("/api/alerts/evaluate")
def alerts_evaluate():
    fired = alerts.evaluate(state.live.snapshot(None))
    return {"fired": fired, **alerts.snapshot()}


@app.post("/api/alerts")
def alerts_create(rule: AlertRuleIn):
    try:
        return alerts.add_rule(rule.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.patch("/api/alerts/{rule_id}")
def alerts_update(rule_id: str, patch: AlertRulePatch):
    updated = alerts.update_rule(rule_id, patch.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(404, f"unknown alert rule {rule_id}")
    return updated


@app.delete("/api/alerts/{rule_id}")
def alerts_delete(rule_id: str):
    if not alerts.delete_rule(rule_id):
        raise HTTPException(404, f"unknown alert rule {rule_id}")
    return {"deleted": rule_id, **alerts.snapshot()["counts"]}


@app.post("/api/alerts/{rule_id}/test")
def alerts_test(rule_id: str):
    event = alerts.test_rule(rule_id)
    if not event:
        raise HTTPException(404, f"unknown alert rule {rule_id}")
    return {"event": event, "events": list(alerts.events)[:20]}


@app.websocket("/ws/tracks")
async def ws_tracks(websocket: WebSocket, cluster: str = "all"):
    await websocket.accept()
    try:
        while True:
            payload = state.snapshot(cluster)
            await websocket.send_text(json.dumps(payload, separators=(",", ":")))
            await asyncio.sleep(1.0)
    except (WebSocketDisconnect, RuntimeError, ConnectionError):
        return
    except asyncio.CancelledError:
        raise


@app.websocket("/ws/alerts")
async def ws_alerts(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            fired = alerts.evaluate(state.live.snapshot(None))
            payload = alerts.snapshot()
            payload["new_event_ids"] = [event["id"] for event in fired]
            payload["server_time"] = time.time()
            await websocket.send_text(json.dumps(payload, separators=(",", ":")))
            await asyncio.sleep(2.0)
    except (WebSocketDisconnect, RuntimeError, ConnectionError):
        return
    except asyncio.CancelledError:
        raise


@app.get("/api/four-model/status")
def four_model_status_view():
    """Four-model live wiring status (honest provenance + blockers)."""
    return state.live.four_model_status()


@app.get("/api/track-events")
def track_events_view(camera_id: str | None = None, limit: int = Query(200, ge=1, le=1000)):
    """Latest four-model TrackEvents per live track, with provenance."""
    items = state.live.track_events(cam_id=camera_id, limit=limit)
    return {
        "enabled": state.live.four_model_enabled,
        "mode": state.live.four_model_mode if state.live.four_model_enabled else None,
        "events": items,
        "count": len(items),
    }


@app.get("/api/live")
def live_stub():
    return JSONResponse(
        {
            "ok": False,
            "reason": "Phase 2 serves a replay of real processed tracks plus the live NYC DOT overlay when enabled.",
            "replay": "/api/replay",
            "track_stream": "/ws/tracks",
            "alert_stream": "/ws/alerts",
            "frames": "/api/cameras/{camera_id}/frame",
        },
        status_code=200,
    )


@app.get("/data/samples/{camera_id}/still.jpg")
def sample_still(camera_id: str):
    p = DATA_DIR / "samples" / camera_id / "still.jpg"
    if not p.exists():
        raise HTTPException(404, "no sample")
    return FileResponse(p)


if CROPS_DIR.exists():
    app.mount("/crops", StaticFiles(directory=str(CROPS_DIR)), name="crops")
else:
    CROPS_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/crops", StaticFiles(directory=str(CROPS_DIR)), name="crops")
app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
