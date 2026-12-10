# Overlook Shard Merge + Smoothness Audit — 2026-12-10

Catalogue-only merge of the committed regional shards into
`data/camera_catalog.jsonl`, plus a smoothness audit of the API/UI code paths
at the new scale. No service was started or restarted (the Overlook service is
off on this host; the audit ran direct function calls).

## Result: 7,462 → 11,526 catalogue cameras (+4,064 net new)

| Scope | Before | After |
|---|---:|---:|
| Global snapshot catalogue (`data/camera_catalog.jsonl`) | 7,462 | **11,526** |
| Repo total incl. curated clusters (46, unchanged) | 7,508 | **11,572** |
| Catalogue size | 6.8 MB | 11,491,718 bytes (11.0 MB) |

Region 1 is **pending** (see below): this merge intentionally excludes it.
When its final shard lands, re-running the documented merge is idempotent.

## Merge (documented command, real run)

```bash
nice -n 19 .venv/bin/python tools/harvest_official_cameras.py \
  --merge-shards reports/harvest-region2.jsonl reports/harvest-region3.jsonl
# region2: rows 2937, valid 2937, invalid 0, added 1875, deduped {id 1062}
# region3: rows 4887, valid 3650, invalid 1237, added 2189, deduped {id 1456, location 5}
# total 11526; validation_errors []
nice -n 19 .venv/bin/python tools/harvest_official_cameras.py --validate
# 11526 rows; VALIDATION OK (schema, unique ids/urls, closed polygons, verified flags)
```

Dedupe is by id, then media URL, then rounded location + normalised name
(`tools/harvest_official_cameras.py: dedupe`), after per-row schema/verification
validation (`validate_rows`: required keys, `verified_live`, `verified_at`,
image/static URL, lat/lon range, closed FOV ring, non-empty name).

### Why 1,237 region-3 rows did not merge (honest schema exclusion)

All 1,237 Japan MLIT rows carry `lat: null`, `lon: null`,
`camera_fov_polygon: null` — the MLIT list pages publish image URLs, names,
prefecture and road section, but no coordinates. They fail the catalogue
schema (non-numeric lat/lon, polygon not a closed ring) and are dropped and
counted as `invalid`, exactly as the merge tool is designed to do. They are
**not** fabricated onto the map with a bureau centroid: honest geometry rules
in `AGENTS.md` forbid inventing coordinates or polygons. The verified Japan
media inventory remains in `reports/harvest-region3.jsonl`; if a keyless MLIT
coordinate source is verified later, those rows can be geocoded from it and
merged. (The brief's "expect exceed" for Japan therefore does not hold for
the geocoded catalogue; Taiwan and Spain do exceed.)

### Before → after per cluster

| Cluster | Before | After | Δ |
|---|---:|---:|---:|
| british_columbia | 1,032 | 1,032 | 0 |
| caltrans_d10 / d11 / d12 | 153 / 315 / 369 | 153 / 315 / 369 | 0 |
| finland_helsinki / oulu / tampere / turku | 249 / 290 / 216 / 57 | same | 0 |
| france_lyon | 15 | 15 | 0 |
| hong_kong | 1,013 | 1,013 | 0 |
| netherlands_rws | 24 | 24 | 0 |
| norway_vegvesen | 917 | 917 | 0 |
| nyc_dot | 962 | 962 | 0 |
| queensland | 137 | 137 | 0 |
| singapore_lta | 8 | 8 | 0 |
| **spain_dgt** | 0 | **1,875** | **+1,875** |
| sydney | 253 | 253 | 0 |
| **taiwan_freeway** | 0 | **1,289** | **+1,289** |
| **taiwan_highway_bureau** | 1,452 | **2,352** | **+900** |
| **Total** | **7,462** | **11,526** | **+4,064** |

## Pending region 1 (timeout path — explicit)

At merge time the region-1 leaf was still running: process probing North
Carolina (1306 candidates; 100/1306 probed after ~38 min under sustained host
load 5–11), with New York still to run afterwards; no region-1 commit on
`main` (HEAD `e0ae949`), and `reports/harvest-region1.jsonl` (mtime 04:02)
still holds the pre-NC checkpoint. Per the brief, the merge proceeded on the
timeout path with this explicit pending-region1 note rather than merging
partial checkpoint rows as final.

Dry-run of the current (partial) region-1 shard against the pre-merge
catalogue, for sizing only — **not merged**:

```bash
cp <pre-merge catalogue> scratch.jsonl
nice -n 19 .venv/bin/python tools/harvest_official_cameras.py \
  --out scratch.jsonl --merge-shards reports/harvest-region1.jsonl
# rows 8015, valid 8015, invalid 0, added 6171, deduped {id 1844} -> 13633
```

So when the final region-1 shard lands (CO/MN/FL/NC/NY + DriveBC/Caltrans),
expect roughly +6.2k more cameras (FL 3,669, MN 1,515, CO 987 in the current
checkpoint, plus NC/NY still probing), taking the catalogue to ~17.7k.
Re-run the merge command above with all three shards; already-merged rows
dedupe out by id/URL.

## Smoothness audit at 11.5k (service off — direct function calls)

Host load was ≥5 for most of the audit window (Contabo load1m 4.5–11.4), so
wall-clock numbers below are pessimistic; medians are shown. Method: timed
Python snippets calling the exact code paths the API/UI use
(`RadarState.camera_public`, `clusters_public`, `server.views.overview`),
with the merged catalogue injected into state. No pagination or bbox endpoint
exists in the server today (see notes), so those are measured as the
equivalent in-process scans.

| Path | p50 | p95 | Notes |
|---|---:|---:|---|
| Catalogue JSONL load (`read_jsonl`, 11.5 MB) | 1,431 ms | 2,609 ms | Startup/merge only; not per-request. |
| Catalogue validate (`validate_rows`) | 122 ms | 207 ms | Offline tooling only. |
| Global cache load (`load_catalog_cache`, 2,078 curated-globe cams) | 58 ms | 148 ms | Existing on-disk globe cache path. |
| `GET /api/cameras` (all, unpaginated, `camera_public` × 11,572) | 141 ms | 730 ms | 13.8 MB JSON when encoded. |
| `GET /api/cameras?cluster=spain_dgt` (filter + render 1,875) | 20 ms | 40 ms | 2.2 MB JSON. |
| `GET /api/cameras?cluster=taiwan_freeway` (render 1,289) | 32 ms | 48 ms | |
| `GET /api/clusters` (`clusters_public`) | 8 ms | 13 ms | Linear. |
| `GET /api/overview` **before fix** | 985 ms | 1,507 ms | Quadratic (below). |
| `GET /api/overview` **after fix** | ~100–300 ms | — | One pass; see fix note. |
| Viewport bbox scan, Spain country box (1,872 hits) | 11 ms | 17 ms | Equivalent in-process scan; no bbox endpoint exists. |
| Viewport bbox scan, Madrid box (253 hits) | 14 ms | 17 ms | |
| Viewport bbox scan, Taipei box (691 hits) | 12 ms | 35 ms | |

### Finding (fixed): quadratic overview tally

`server/views.py: overview()` looped `for meta in clusters: for cam in
cameras:` and re-ran `camera_public()` per matching camera — so each camera
was rendered once per cluster dimension in the scan structure (the scan
itself is clusters × cameras). At 24 clusters × 11,572 cameras the instrumented
tally measured ~197 ms p50 (old) vs ~97–105 ms p50 (new one-pass) under load,
and full `overview()` p95 dropped from ~1.5 s to the same band as the plain
all-cameras render. The fix groups status counts in a single pass; output was
verified identical (per-cluster counts and totals) against a replica of the
old algorithm on the full 11,572-camera state.

Regression test: `test_overview_counts_every_camera_once`
(`tests/test_ui_views.py`) asserts per-cluster counts match a direct count,
totals sum to the camera count, and `camera_public` runs once per camera
(plus once inside `snapshot()`).

### Notes (not changed — linear, but worth watching)

- **No pagination exists.** `GET /api/cameras` returns every camera
  (11,572 rows / ~13.8 MB JSON at this scale; ~141 ms p50 to render under
  load). The UI never calls it unfiltered at globe level — it uses
  `/api/overview` (cluster beacons) and `/api/clusters/{id}` (per-cluster
  cameras, MapLibre clusters them client-side). If the globe catalogue is
  ever wired into the live UI (follow-up already noted in
  `reports/camera-harvest-2026-12-10.md`), add server-side pagination and a
  bbox/cluster-viewport query before serving the full list; a plain bbox scan
  is linear (~11–14 ms at 11.5k) and would be the right shape.
- **The merged catalogue is not yet served live.** `data/camera_catalog.jsonl`
  is the verified record; `ingest/global_cameras.py` still serves only
  Finland/Hong Kong/NSW (+ curated clusters). Wiring the new `source.kind`
  values into `snapshot_url`/cadence/cluster metadata remains the follow-up
  noted in the 2026-12-10 harvest report. Nothing in this merge changes what
  the running UI shows.
- 11.0 MB JSONL is still comfortably diffable; split by cluster only past
  ~20 MB (e.g. once region 1 lands it will be ~18 MB — borderline).

## Tests

```bash
nice -n 19 .venv/bin/python tools/harvest_official_cameras.py --validate
# 11526 rows; VALIDATION OK
nice -n 19 .venv/bin/python -m pytest \
  tests/test_global_cameras.py tests/test_feed_registry.py tests/test_ui_views.py
# 29 passed
```
