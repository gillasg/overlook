# Overlook — Public CCTV Spatial Engine

Overlook turns verified public street cameras into a live, searchable 3D city radar:
people and vehicles are detected, tracked, projected onto real GPS coordinates, matched
across neighbouring cameras, and queried in plain English. Phase 3 federates five
clusters in four cities, adds a spatio-temporal Re-ID graph with hand-off timelines,
attribute/SigLIP search and a live-only rolling-baseline anomaly engine.

![Overlook 3D city radar](docs/radar.jpg)

Every feed, endpoint and coordinate in `config/clusters.json` traces to a live probe in
[`docs/feed-registry.md`](docs/feed-registry.md) (2026-12-08) or the earlier
[`../docs/cctv-live-feeds-audit.md`](../docs/cctv-live-feeds-audit.md) (2026-12-06).
Hand-placed and freeway geometry is `pose-derived`; treat it as approximate until a
landmark calibration with `tools/calibrate_homography.py`.

## Verified clusters

| Cluster | City | Cameras | Source | Geometry |
|---|---|---|---|---|
| `shinjuku` | Tokyo | 8 × 1080p30 | YouTube HLS (residential proxy) | 572 m walking corridor |
| `shibuya` | Tokyo | 4 × 1080p30 | YouTube HLS (residential proxy) | one ~300 m street |
| `times_square` | New York | 14 × 352×240@1fps + 4 × 1080p30 | NYC DOT JPEG (keyless) + YouTube HLS | 4-block grid, 300 m |
| `caltrans_d12_santa_ana` | Santa Ana | 7 × 720p/432p @25–30 | Caltrans D12 HLS (keyless) | freeway interchange arc |
| `caltrans_d11_san_diego` | San Diego | 9 × 1024p/480p @20–30 | Caltrans D11 HLS (keyless) | I-905 / SR-125 corridor |

Caltrans is vehicle-only (no pedestrians). The district JSON advertises many dead
playlists, so each camera in `config/` carries its own `ffprobe` result. Rejected public
feeds and exact probe reasons (TfL, Windy, Singapore, TripCheck, WSDOT, FDOT, TxDOT, UK
National Highways, Hong Kong TD, Taiwan MOTC, DriveBC, Finland Digitraffic and more) are
listed in [`docs/feed-registry.md`](docs/feed-registry.md).

## Served camera catalogue

`data/camera_catalog.jsonl` is the merged, live-probed regional catalogue (19,552 rows
on 2026-12-10: DriveBC, Caltrans D10/D11/D12, Florida 511, New York 511, Minnesota,
Colorado, Norway, Spain DGT, Taiwan Highway Bureau/Freeway, Queensland, NSW, Hong Kong,
Finland, Netherlands, Lyon and Singapore). At startup `server/camera_catalog.py`
validates every row, dedupes it against the config clusters and the keyless global
catalogue (camera id, media URL, rounded lat/lon + normalised name) and merges it into
the running registry. No row is counted without being served.

**Status pill / advertised count.** The pill states `/api/overview → camera_total`,
which equals `sum(status_counts)` and the number of cameras `/api/cameras` can return:

```
"cams" pill = camera_total = len(registry)
            = config clusters + keyless global catalogue + file catalogue (deduped)
```

`catalog_total` is the raw JSONL row count and `catalog_served` is every validated row
(a row that dedupes onto an already-served camera still counts as served).
`/api/overview.catalog` carries the loader report: `rows`, `loaded`, `skipped`,
per-reason counts, `matched_existing`, `with_coordinates`/`without_coordinates` and
`elapsed_ms`. Rows failing schema, media-URL, verified-live or coordinate checks are
skipped and counted by reason; nothing is silently dropped.

**Pagination thresholds.** `/api/cameras` and `/api/clusters/{id}` return the whole set
when it is at most 1,000 cameras; above that they page at 1,000 and report `total`,
`offset`, `limit`, `truncated` and `next_offset` (`limit` caps at 5,000). `/api/cameras`
also accepts a `bbox=min_lon,min_lat,max_lon,max_lat` viewport filter and `map_only=true`.
The UI paints a city's first 1,000 cameras and streams the remaining pages up to 5,000;
the world view draws one aggregated beacon per cluster, so 19.5k dots are never rendered.

**No-coordinate rows.** A validated row without `lat`/`lon` stays searchable in
`/api/cameras` with `has_coordinates: false`, shows "no coordinates · search only" in
the command palette, and is excluded from map beacons. Set
`OVERLOOK_CAMERA_CATALOG=0` to run the small config-only registry (pytest does).

## Phase 3 — federation, trajectories, search and anomalies

- **City / cluster switcher.** The top bar is generated from `/api/clusters`, groups
  Tokyo / New York / Santa Ana / San Diego, flies the MapLibre camera to each cluster,
  filters the camera wall and stats, and shows operator attribution plus
  `verified-live feed` and `pose-derived · unverified` provenance. Keys `1–9` switch.
- **Cross-camera Re-ID graph.** `pipeline/reid_graph.py` links a track exit to adjacent
  entries using geodesic distance, person/vehicle speed bounds, a travel-time window and
  an appearance cosine gate. Output is a multi-camera trajectory with a hand-off timeline
  (gap, distance, implied speed, appearance score), rendered as interactive polylines and
  timeline cards. It is explicitly a candidate corridor, not an identity.
- **Pluggable appearance.** OSNet-AIN when its checkpoint exists, SigLIP's image tower on
  request, and a deterministic CPU `color-patch-v1` descriptor (HSV histograms + 3×3
  spatial patches + edge energy) for fast local runs and pytest.
- **Natural-language search.** `pipeline/text_search.py` parses colours, classes and
  accessories (`"red jacket"`, `"yellow cab"`, `"person with backpack"`, `"white van"`),
  ranks with SigLIP text-to-crop when available, and falls back to measured HSV
  attributes on CPU. Results carry match reasons and highlight pins on the map.
- **Rolling-baseline anomalies.** Per-camera live counts feed a bounded rolling
  mean/std; spikes and drops are reported with transparent z-scores. Replay footage never
  enters the baseline.
- **Optional `gemini-decision-1` triage.** A cleanly isolated REST client, enabled only by
  `OVERLOOK_GEMINI_DECISION_ENABLED=1` + `GEMINI_API_KEY`; disabled by default, mocked in
  tests, and advisory only.
- **GPU worker.** `tools/colab_reid_l4.py` exports OSNet/SigLIP descriptors or LoRA-trains
  the OSNet backbone on Colab L4; `tools/colab_l4.sh` wires it into the full run.

## Phase 2 — live spatial UI

- **Docked live feed inspector.** `/api/cameras/{id}/frame` proxies one JPEG at a time;
  `?annotate=1` burns boxes, reticles and telemetry into the image.
- **Camera wall.** `2×2` / `3×3` grids (`G`) with per-tile provenance.
- **LIVE vs ARCHIVE everywhere.** Live overlay tracks pulse cyan; replay, cached captures
  and replayed trajectories stay amber with an absolute timestamp.
- **Search filters.** `mode=all|live|historical`, `window=5m|1h|24h|all`,
  `sort=relevance|live|recent`.
- **Crowd analytics.** `/api/crowd` per-camera live/history counts, 12-point trend and
  baseline delta; the `Crowd Heat` layer (`H`).
- **Watchlist alerts.** `/api/alerts` + `/ws/alerts` evaluate crowd thresholds, query
  matches and dwell rules against the live overlay.
- **Keyboard:** `/` search, `L` live-only, `3` buildings, `H` heat, `G` wall,
  `T` trajectories, `A` anomalies, `1–9` clusters, `Esc` close panels.

## Quick start (local CPU smoke test, real frames)

```bash
cd overlook
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python torch torchvision --index-url https://download.pytorch.org/whl/cpu
uv pip install --python .venv/bin/python -r requirements.txt

# 0. Probe a keyless public DOT district (no proxy, no key).
.venv/bin/python -m ingest.caltrans --district d12 --lat 33.7909 --lon -117.8904 --radius 1800

# 1. Pull fresh live frames through the residential proxy (YouTube) and direct (DOT).
.venv/bin/python -m ingest.capture_samples --cluster all

# 2. Run YOLOv11 + ByteTrack + homography + appearance Re-ID + search indexing.
.venv/bin/python -m pipeline.run_local --cluster all

# 3. Boot the API + 3D radar (the user unit uses port 8085).
.venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8085
# open http://127.0.0.1:8085
```

One command for steps 1–2:

```bash
./scripts/smoke.sh
```

## GPU / Colab L4

```bash
./tools/colab_l4.sh <account>
```

The launcher uploads the repo to a Colab L4 session with `colab-acct <account>`, downloads
the OSNet-AIN checkpoint, runs the full pipeline (`yolo11m` + 1920 px wide shots) with
OSNet embeddings, exports `reid_embeddings.json`, downloads the processed tracks, search
index and Shibuya benchmark, then stops the session and checks
`Active assignments: 0` twice. Outputs land in `data/colab/`.

Re-ID-only runs:

```bash
python tools/colab_reid_l4.py --mode embed --backend osnet --device cuda
python tools/colab_reid_l4.py --mode finetune --labels data/reid_labels.jsonl --out data/tracks/reid_lora.pt
```

## Verified local run (2026-12-08)

- 17 sample cameras: 9 YouTube (4 Shinjuku / 4 Shibuya / 1 Times Square HD), 2 NYC DOT
  direct, and 6 Caltrans D12/D11 freeway cameras direct. The residential tablet proxy was
  offline during this build, so the YouTube samples reuse the 2026-12-06 verified captures.
- CPU pipeline: 86 tracks / 34 people / 52 vehicles / 3 multi-camera trajectories.
- `pytest`: 112 passed. Headless MapLibre UI: city switcher, inspector frame, camera wall,
  3D toggle, trajectory hand-off timeline, filtered search, alerts and anomaly panel all
  pass with zero page/console errors.
- Tokyo YouTube IDs remain the ones live-verified on 2026-12-06. During this build the
  residential tablet proxy was offline, so no new YouTube IDs were probed; no datacenter
  YouTube request was attempted.
- Caltrans probe: 16 of 44 advertised D12/D11 playlists near the two centres were live;
  only the verified ones entered `config/`.
- Shibuya validator: the operator's burnt-in counter read 12 people on all eight frames;
  YOLOv11n counted 4–9 (mean absolute error 4.75, 40% relative). Reported as a Phase 1
  baseline, not a finished crowd counter.

## Layout

```
config/clusters.json       verified cameras, GPS, FOV cones, homographies
ingest/                    shared HLS reader, YouTube proxy puller, Caltrans + NYC DOT
pipeline/                  YOLOv11, ByteTrack, appearance Re-ID graph, text search, anomalies
server/                    FastAPI REST + WebSocket, frame proxy, crowd, trajectories, alerts
web/                       MapLibre GL 3D radar + city switcher, viewer/wall, timelines
tools/                     calibration, Shibuya benchmark, Colab L4, Re-ID worker
docs/feed-registry.md      every accepted and rejected feed with its live probe reason
data/samples/              small verified JPEG frames + capture/probe metadata
data/tracks/replay.jsonl   real processed tracks, trajectories and entities
tests/                     API, geometry, Re-ID, search, anomaly, triage and UI smoke
```

## Environment

All settings use the `OVERLOOK_` prefix. Legacy `SAMARITAN_` names are still read as a
silent fallback so old shells keep working.

| Variable | Purpose |
|---|---|
| `OVERLOOK_SOCKS_PROXY` | Residential proxy (default `socks5h://127.0.0.1:1081`) |
| `OVERLOOK_LIVE` | Set `0` to disable the live NYC DOT overlay and anomaly sampler |
| `OVERLOOK_YTDLP_COOKIES` | Cookie file when YouTube asks for a sign-in |
| `OVERLOOK_YTDLP_EXTRACTOR_ARGS` | Extra yt-dlp extractor arguments |
| `OVERLOOK_YOLO_WEIGHTS` | Override the YOLOv11 checkpoint |
| `OVERLOOK_REID_EMBEDDER` | `auto|osnet|siglip|color` appearance backend |
| `OVERLOOK_CACHE` | Model cache directory |
| `OVERLOOK_GEMINI_DECISION_ENABLED` | `1` to arm optional Gemini triage |
| `GEMINI_API_KEY` | Key for triage; absent means the endpoint returns `skipped` |
| `OVERLOOK_GEMINI_DECISION_MODEL` | Triage model id (default `gemini-decision-1`) |
| `OVERLOOK_PORT` | Port used by `scripts/smoke.sh` |

## Scope

- Public, already-published streams only. Footage is read in 5 s HLS segments and
  discarded; nothing is re-broadcast. The in-app viewer serves one proxied JPEG at a time.
- No archive publication or raw-frame redistribution.
- YouTube ingestion must egress through a residential proxy; datacenter IPs are blocked.
- NYC DOT and Caltrans run direct/keyless.
- Geometry is honest: pose-derived homographies stay `verified: false` until landmark
  calibration. Credentials and private/Shodan-style cameras are out of scope.
