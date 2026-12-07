# Architecture

```
live feeds ──► ingest/ ──► pipeline/ ──► data/tracks/replay.jsonl ──► server/ ──► web/
              │             │                     │                      │
              │             │                     └─ search_index.json ───┘
              │             └─ data/crops (track JPEGs)
              └─ YouTube 5 s HLS segments (residential proxy) + NYC DOT 1 fps JPEG
```

## 1. Ingest (`ingest/`)

- `youtube_hls.py` resolves a live manifest with `yt-dlp` through
  `OVERLOOK_SOCKS_PROXY` (default `socks5h://127.0.0.1:1081`), fetches one 5 s segment,
  decodes it with ffmpeg, and deletes it. The last sequence number prevents reprocessing;
  any error re-resolves the manifest with capped exponential backoff.
- `nyc_dot.py` polls `webcams.nyctmc.org` directly (keyless), hashes each JPEG, and only
  emits changed frames. `Last-Modified` is retained as an honest freshness signal.
- `capture_samples.py` writes a short sequence per camera plus a full-resolution
  `still.jpg` for calibration, and records proxy/segment/hash metadata in `meta.json`.
- `health.py` keeps per-camera state (`online`, `degraded`, `offline`, reconnect count,
  latency, last frame age) and flushes `data/status.json`.

## 2. Geometry (`pipeline/geo.py`)

Each camera stores a 4-point `pixel_pts ↔ gps_pts` homography. The transform is solved
in local metres for numerical stability. `pose_homography_pairs` derives those four
points from a hand-placed camera pose on a flat-ground assumption; `calibrate_homography.py`
replaces them with real landmark clicks and flips `verified` to true only below 8 m RMSE.
The same pose generates the ground FOV polygon used by the 3D radar.

## 3. Vision (`pipeline/`)

1. **YOLOv11** (`ultralytics`) detects people (`person`) and vehicles (`car`,
   `motorcycle`, `bus`, `truck`). Wide establishing shots run at 1920 px; corridor cams at
   960 px.
2. **ByteTrack** (`bytetrack.yaml`) assigns persistent track IDs per camera. Each camera
   gets its own tracker so state never leaks between feeds.
3. The bottom-centre of each box is projected through the camera homography to
   `(lat, lon)`. Points farther than the camera's useful ground range are dropped.
4. **OSNet-AIN x1.0** (vendored architecture, 512-D, HF checkpoint) embeds person crops.
   A mutual-best matcher combines cosine similarity with ground distance and a
   walking-speed gate (0.25–3.2 m/s when the time gap is >4 s), and labels results as
   `handoff_candidate`, never as a confirmed identity.
5. **SigLIP** embeds the track crops. Text queries are normalised and compared by
   cosine; the index is saved as `data/tracks/search_index.json`.

## 4. Replay and live overlay (`data/tracks/replay.jsonl`, `server/live.py`)

One JSON document with `tracks`, `entities`, `clusters` and per-camera stats. Each track
contains a local observation timeline (`t`, `lat`, `lon`, `px`), its crop path and the
cross-camera `entity_id`. The server loops these real tracks with per-track phase offsets,
so the radar moves continuously without pretending to be a live GPU feed.

When `OVERLOOK_LIVE` is enabled, two keyless NYC DOT cameras are polled at ~1 fps, run
through YOLOv11 + ByteTrack and projected to GPS. The newest JPEG per live camera is kept
in memory only for `/api/cameras/{id}/frame`; the tracker drops tracks after 8 s of
silence. Everything from this overlay is labelled `LIVE`; replay is `ARCHIVE`.

## 5. Server (`server/`)

FastAPI exposes clusters, cameras, tracks, entities, search, crowd and links, plus:

- `/api/cameras/{id}/frame` — one JPEG at a time from the live buffer, verified capture
  or track crop, with `X-Feed-State: LIVE|ARCHIVE`. `?annotate=1` burns boxes and
  telemetry into the image.
- `/api/cameras/{id}/telemetry` — frame source, FPS, latency, detections, crowd row.
- `/api/search` — SigLIP archive results plus keyword-matched live detections, filtered
  by mode/time window and ordered by relevance, live-first or recency (`server/search.py`).
- `/api/crowd` — per-camera live/history counts, 12-point trend, baseline delta.
- `/api/links` — archive handoffs plus live cross-camera pairs with distance/travel time.
- `/api/alerts` + `/ws/alerts` — watchlist rule CRUD, evaluation and event push
  (`server/alerts.py`).
- `/ws/tracks` — 1 Hz snapshot with tracks, links, cameras and crowd-independent stats.

Static `/crops` serves saved track JPEGs. The server has no network access to feeds;
ingestion and GPU work happen offline or on Colab.

## 6. Web (`web/`)

MapLibre GL JS with the keyless OpenFreeMap `liberty` style, restyled into a near-black
city with 3D building extrusions and a one-click flat mode. Layers: pulsing camera FOV
cones, camera markers, source-coloured entity dots, weighted crowd heatmap, live/archive
cross-camera ribbons and a selected entity trace.

The HUD includes a camera grid, docked live feed inspector (`viewer.js`), 2×2/3×3 camera
wall, filtered plain-English search, track detail panel, crowd sparklines, alerts drawer
and event ticker. Keyboard: `/`, `L`, `3`, `H`, `G`, `Esc`. No build step; ES modules and
CDN assets only.

## 7. Colab L4

`tools/colab_l4.sh` packages code + verified samples, creates an L4 session with
`colab-acct <account>`, uploads, runs `pipeline.run_local --device cuda`, downloads the
processed tracks/index/benchmark, stops the session, and asserts `Active assignments: 0`
twice. The local and GPU paths share the same pipeline code.
