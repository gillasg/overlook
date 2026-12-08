# Architecture

```
live feeds ──► ingest/ ──► pipeline/ ──► data/tracks/replay.jsonl ──► server/ ──► web/
              │             │                     │                      │
              │             │                     ├─ search_index.json ──┘
              │             │                     └─ trajectories (Re-ID graph)
              │             └─ data/crops (track JPEGs)
              └─ HLS: YouTube (residential proxy) + Caltrans (direct) + NYC DOT 1 fps JPEG
```

## 1. Ingest (`ingest/`)

- `hls.py` is the single read-and-discard HLS reader: resolve a manifest, follow a
  master playlist to its variant chunklist, download one 5 s segment, decode with ffmpeg,
  delete it. Sequence numbers suppress duplicates and errors re-resolve with capped
  backoff.
- `youtube_hls.py` subclasses that reader and resolves YouTube manifests with `yt-dlp`
  through `OVERLOOK_SOCKS_PROXY`; it never lets a YouTube request leave from a datacenter
  IP.
- `caltrans.py` reads the keyless Caltrans district JSON, normalises lat/lon/direction,
  ffprobes each advertised playlist, and keeps only cameras whose stream is genuinely
  live. Direct egress; no proxy. `probe_cameras` returns a probe block stored on every
  config entry.
- `nyc_dot.py` polls `webcams.nyctmc.org` directly (keyless), hashes each JPEG, and only
  emits changed frames. `Last-Modified` is retained as an honest freshness signal.
- `capture_samples.py` dispatches by source kind (`youtube_hls`, `nyc_dot_jpeg`,
  `caltrans_hls`), writes a short frame sequence plus `still.jpg`, and records
  proxy/segment/hash/probe metadata in `meta.json`. A dead Caltrans playlist falls back to
  the operator's 5 s static JPEG and is marked `verified_live: false` in that capture.
- `health.py` keeps per-camera state (`online`, `degraded`, `offline`, reconnect count,
  latency, last frame age) and flushes `data/status.json`.

## 2. Geometry (`pipeline/geo.py`)

Each camera stores a 4-point `pixel_pts ↔ gps_pts` homography. The transform is solved
in local metres for numerical stability. `pose_homography_pairs` derives those four
points from a hand-placed camera pose on a flat-ground assumption; `calibrate_homography.py`
replaces them with real landmark clicks and flips `verified` to true only below 8 m RMSE.
The same pose generates the ground FOV polygon used by the 3D radar. The pipeline scales
foot pixels from the decoded frame back to the camera's native resolution before
projecting, so a 960 px sample does not silently double a walking distance.

## 3. Vision and Re-ID (`pipeline/`)

1. **YOLOv11** (`ultralytics`) detects people and vehicles. Wide shots run at 1920 px;
   corridor cams at 960 px; Caltrans freeway frames use a 420 m ground gate.
2. **ByteTrack** assigns persistent track IDs per camera, one tracker per feed.
3. The bottom-centre of each box is projected through the homography to `(lat, lon)`.
4. **Appearance** (`appearance.py`) is pluggable: OSNet-AIN 512-D when its checkpoint is
   present, SigLIP's image tower on request, and a deterministic `color-patch-v1` CPU
   descriptor (HSV histograms + 3×3 spatial patches + edge energy + vertical bands) as the
   fast default. Backends are never mixed inside one index.
5. **Spatio-temporal graph** (`reid_graph.py`) links track exits to entries on adjacent
   cameras using geodesic distance, realistic speed bounds (person 0.2–3.5 m/s, vehicle
   1–45 m/s), a travel-time window and an appearance cosine gate. Greedy one-in/one-out
   assignment yields multi-camera trajectories with a hand-off timeline. Live pairs are
   proximity-only and explicitly say `appearance: unavailable`.
6. **Natural-language search** (`text_search.py`) parses colours, classes and accessories,
   then ranks with SigLIP text-to-crop when available or with measured HSV attributes on
   CPU. Every result carries `match_reasons` and the backend name.
7. **SigLIP** still embeds crops for the archive index (`siglip_search.py`); if the model
   is unavailable the index stores attributes only and search degrades honestly.
8. **Rolling baseline** (`anomaly.py`) keeps a bounded live count history per camera and
   reports spikes/drops as transparent z-scores. **Gemini triage**
   (`gemini_decision.py`) is optional, gated by env, and returns advisory JSON only.

## 4. Replay and live overlay (`data/tracks/replay.jsonl`, `server/live.py`)

One JSON document with `tracks`, `trajectories`, `entities`, `clusters` and per-camera
stats. Each track contains a local observation timeline (`t`, `lat`, `lon`, `px`), its
crop path and the trajectory `entity_id`. The server loops these real tracks with
per-track phase offsets, so the radar moves continuously without pretending to be a live
GPU feed.

When `OVERLOOK_LIVE` is enabled, two keyless NYC DOT cameras are polled at ~1 fps, run
through YOLOv11 + ByteTrack and projected to GPS. The newest JPEG per live camera is kept
in memory only for `/api/cameras/{id}/frame`; the tracker drops tracks after 8 s of
silence. Everything from this overlay is labelled `LIVE`; replay is `ARCHIVE`. The anomaly
monitor samples only this overlay every 5 s.

## 5. Server (`server/`)

FastAPI exposes clusters, cameras, tracks, entities, trajectories, search, crowd, links,
anomalies and alerts, plus:

- `/api/cameras/{id}/frame` — one JPEG at a time from the live buffer, verified capture
  or track crop, with `X-Feed-State: LIVE|ARCHIVE`. `?annotate=1` burns boxes and
  telemetry into the image.
- `/api/cameras/{id}/telemetry` — frame source, FPS, latency, detections, crowd row.
- `/api/trajectories` — archive graph trajectories plus proximity-only live pairs, with
  node, hand-off, distance and travel-time detail and honest `LIVE`/`ARCHIVE` badges.
- `/api/search` — SigLIP/attribute archive results plus keyword-matched live detections,
  filtered by mode/time window and ordered by relevance, live-first or recency; returns
  `parsed`, `match_reasons` and map `highlights`.
- `/api/crowd` — per-camera live/history counts, 12-point trend, baseline delta.
- `/api/links` — archive handoffs plus live cross-camera pairs with distance/travel time.
- `/api/anomalies` — live-only rolling baselines and z-scored flags.
- `/api/triage` — optional advisory triage; returns `skipped` when gates are off.
- `/api/alerts` + `/ws/alerts` — watchlist rule CRUD, evaluation and event push.
- `/ws/tracks` — 1 Hz snapshot with tracks, links, trajectories, cameras and stats.

Static `/crops` serves saved track JPEGs. The server has no network access to feeds;
ingestion and GPU work happen offline or on Colab.

## 6. Web (`web/`)

MapLibre GL JS with the keyless OpenFreeMap `liberty` style, restyled into a near-black
city with 3D building extrusions and a one-click flat mode. Layers: pulsing FOV cones,
camera markers, source-coloured entity dots, weighted crowd heatmap, live/archive
cross-camera ribbons, cross-camera trajectory polylines and search pins.

The HUD includes a data-driven city/cluster switcher (Tokyo, New York, Santa Ana, San
Diego) with operator attribution and geometry honesty, a camera grid, docked live feed
inspector, 2×2/3×3 camera wall, filtered plain-English search with match reasons, track
detail, trajectory hand-off timeline, live-baseline anomaly panel, crowd sparklines,
alerts drawer and event ticker. Keyboard: `/`, `L`, `3`, `H`, `G`, `T`, `A`, `1–9`
clusters, `Esc`. No build step; ES modules and CDN assets only.

## 7. Colab L4

`tools/colab_l4.sh` packages code + verified samples, creates an L4 session with
`colab-acct <account>`, uploads, downloads the OSNet-AIN checkpoint, runs
`pipeline.run_local --device cuda` with `OVERLOOK_REID_EMBEDDER=osnet`, exports
`reid_embeddings.json` via `tools/colab_reid_l4.py`, then stops the session and asserts
`Active assignments: 0` twice. The same script can LoRA-fine-tune the OSNet backbone on a
JSONL of labelled crops. Local and GPU paths share the same pipeline code.
