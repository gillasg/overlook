# Overlook — Public CCTV Spatial Engine

Overlook turns verified public street cameras into a live, searchable 3D city radar:
people and vehicles are detected, tracked, projected onto real GPS coordinates, matched
across neighbouring cameras, and queried in plain English. The Phase 2 build adds an
in-app live camera viewer and wall, explicit `LIVE` / `ARCHIVE` provenance, crowd
analytics, cross-camera ribbons and a watchlist alert engine.

![Overlook 3D city radar](docs/radar.jpg)

Every feed, endpoint and coordinate in `config/clusters.json` comes from live probes
recorded in `../docs/cctv-live-feeds-audit.md` (2026-12-06). Hand-placed YouTube geometry
is marked `pose-derived`; treat it as approximate until a landmark calibration is done
with `tools/calibrate_homography.py`.

## Verified clusters

| Cluster | Cameras | Source | Geometry |
|---|---|---|---|
| Shinjuku Kabukicho | 8 x 1920x1080@30 | YouTube HLS (residential proxy) | 572 m walking corridor |
| Times Square / Midtown | 14 x 352x240@1fps + 4 x 1920x1080@30 | NYC DOT JPEG (keyless) + YouTube HLS | 4-block grid, 300 m radius |
| Shibuya Center-gai | 4 x 1920x1080@30 | YouTube HLS (residential proxy) | one ~300 m street, 1 burnt-in AI counter |

## Phase 2 — live spatial UI

- **Docked Live Feed Inspector.** Click any camera row or map marker to open a real frame
  inside the app. The endpoint `/api/cameras/{id}/frame` proxies one JPEG at a time: the
  newest retained live NYC DOT frame when the camera is genuinely live, otherwise the most
  recent verified capture or track crop. `?annotate=1` burns boxes, reticles and telemetry
  into the JPEG server-side.
- **Camera Wall.** `2×2` and `3×3` grids (`G`) monitor several feeds at once. Every tile
  polls the same frame proxy and carries its own provenance badge.
- **LIVE vs ARCHIVE everywhere.** Tracks, map dots, camera rows, search results and the
  inspector carry a pulsing cyan `LIVE` badge with relative age, or an amber `ARCHIVE`
  badge with an absolute timestamp.
- **Search filters.** `/api/search` accepts `mode=all|live|historical`,
  `window=5m|1h|24h|all` and `sort=relevance|live|recent`; the search bar exposes the same
  controls as tabs plus a sort selector.
- **Crowd analytics.** `/api/crowd` returns per-camera live and historical people/vehicle
  counts, a 12-point trend sparkline, baseline delta, FPS and latency. The `Crowd Heat`
  layer (`H`) weights live detections higher than archive replay.
- **Cross-camera tracking.** `/api/links` (also embedded in every snapshot) returns live
  and historical links with distance, travel time and provenance. The map renders cyan
  ribbons for live matches and dashed amber ribbons for archive handoffs.
- **Watchlist alerts.** `/api/alerts` + `/ws/alerts` evaluate crowd thresholds, query
  matches and dwell-time rules against the live overlay, with a drawer, event ticker and
  toasts. Three demo rules ship enabled.
- **3D Buildings toggle.** The top HUD button or `3` fades the building extrusions away
  for a crisp flat radar.
- **Keyboard:** `/` focus search, `L` live-only search, `3` buildings, `H` crowd heat,
  `G` camera wall, `Esc` close panels.

## Quick start (local CPU smoke test, real frames)

```bash
cd overlook
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python torch torchvision --index-url https://download.pytorch.org/whl/cpu
uv pip install --python .venv/bin/python -r requirements.txt

# 1. Pull fresh live frames through the residential proxy and NYC DOT direct.
.venv/bin/python -m ingest.capture_samples --cluster all

# 2. Run YOLOv11 + ByteTrack + homography + OSNet-AIN + SigLIP on those real frames.
.venv/bin/python -m pipeline.run_local --cluster all

# 3. Boot the API + 3D radar.
.venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8811
# open http://127.0.0.1:8811
```

One command for steps 1–2:

```bash
./scripts/smoke.sh
```

## GPU / Colab L4

```bash
./tools/colab_l4.sh <account>
```

The launcher uploads the repo to a Colab L4 session with
`colab-acct <account>`, runs the full pipeline
(`yolo11m` + 1920 px wide shots), downloads the processed tracks, search index and
Shibuya benchmark, then stops the session and checks `Active assignments: 0` twice.

**Verified run (2026-12-06):** NVIDIA L4, 68.1 s end-to-end, 65 tracks / 28 people /
37 vehicles / 4 cross-camera handoff candidates, 0.09 compute units. Outputs land in
`data/colab/`.

## Verified local run (2026-12-06)

- 11 live cameras captured: 8 Shinjuku/4 Shibuya YouTube cams through
  `socks5h://127.0.0.1:1081`, 2 Times Square NYC DOT JPEG cams direct, plus the
  Times Square Crossroads 1080p YouTube anchor.
- CPU pipeline: 56 tracks / 30 people / 26 vehicles / 2 cross-camera handoff candidates.
- `pytest`: 54 passed. Headless MapLibre UI: cluster switch, inspector frame, camera wall,
  3D toggle, filtered search and track trace all pass with zero page errors.
- Shibuya validator: the operator's burnt-in counter read 12 people on all eight frames;
  YOLOv11n counted 4–9 (mean absolute error 4.75, 40% relative). This is reported honestly
  as a Phase 1 baseline, not a finished crowd counter.
- YouTube note: the residential IP was later challenged with `Sign in to confirm you're not
  a bot`. `ingest.capture_samples` now keeps previously verified frames and marks them
  `CACHED` instead of failing the whole run. Set `OVERLOOK_YTDLP_COOKIES=/path/cookies.txt`
  (or `OVERLOOK_YTDLP_EXTRACTOR_ARGS`) to restore live pulls; the captures above were
  pulled live and pass `verified_live: true` in their `meta.json`.

## Layout

```
config/clusters.json       verified cameras, GPS, FOV cones, homographies
ingest/                    YouTube HLS puller + NYC DOT JPEG poller (proxy aware)
pipeline/                  YOLOv11, ByteTrack, OSNet-AIN Re-ID, SigLIP search
server/                    FastAPI REST + WebSocket, frame proxy, crowd, alerts
web/                       MapLibre GL 3D radar + live viewer/wall (vanilla JS modules)
tools/                     calibration, Shibuya benchmark, Colab launcher
data/samples/              small verified JPEG frames + capture metadata
data/tracks/replay.jsonl   real processed tracks used by the radar replay
tests/                     API, geometry, search, crowd, alert and UI smoke checks
```

## Environment

All settings use the `OVERLOOK_` prefix. Legacy `SAMARITAN_` names are still read as a
silent fallback so old shells keep working.

| Variable | Purpose |
|---|---|
| `OVERLOOK_SOCKS_PROXY` | Residential proxy (default `socks5h://127.0.0.1:1081`) |
| `OVERLOOK_LIVE` | Set `0` to disable the live NYC DOT overlay |
| `OVERLOOK_YTDLP_COOKIES` | Cookie file when YouTube asks for a sign-in |
| `OVERLOOK_YTDLP_EXTRACTOR_ARGS` | Extra yt-dlp extractor arguments |
| `OVERLOOK_YOLO_WEIGHTS` | Override the YOLOv11 checkpoint |
| `OVERLOOK_CACHE` | Model cache directory |
| `OVERLOOK_PORT` | Port used by `scripts/smoke.sh` |

## Scope

- Public, already-published streams only. Footage is read in 5 s HLS segments and
  discarded; nothing is re-broadcast. The in-app viewer serves one proxied JPEG at a time.
- No archive publication or raw-frame redistribution.
- YouTube ingestion must egress through a residential proxy; datacenter IPs are blocked.
- NYC DOT and tesseract run direct/keyless.

