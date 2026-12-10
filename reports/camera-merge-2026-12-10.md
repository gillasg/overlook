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

## Final Region 1 merge — 2026-12-10 (supersedes the pending note above)

Host cascade: MacBook was reachable (load ~1.97) but its Overlook checkout
is stale at `4b02acf` with no catalogue/shard, so the merge ran on
**Oracle** (`oracle`, load 5.59/5.28/5.58 at start; Contabo load1m 3.45 was
not used), `nice -n 19` wrapped, foreground. No service was started.

```bash
nice -n 19 .venv/bin/python tools/harvest_official_cameras.py \
  --merge-shards reports/harvest-region1.jsonl
# rows 10830, valid 10830, invalid 0, added 8026,
# deduped {id 1844, url 0, location 960} -> 19552, validation_errors []
nice -n 19 .venv/bin/python tools/harvest_official_cameras.py --validate
# 19552 rows; VALIDATION OK (schema, unique ids/urls, closed polygons, verified flags)
```

The 960 location dedupes are 511NY rows already present as `nyc_dot`
(location + normalised name match, different cluster/kind); the 1,844 id
dedupes are the Caltrans D10–D12 and DriveBC rows already in the catalogue.
No URL dedupes were needed.

### Final totals: 11,526 → 19,552 (+8,026 net new)

| Scope | Before | After |
|---|---:|---:|
| Global snapshot catalogue (`data/camera_catalog.jsonl`) | 11,526 | **19,552** |
| Repo total incl. curated clusters (46, unchanged) | 11,572 | **19,598** |
| Catalogue size | 11,491,718 bytes | 19,057,052 bytes (18.2 MiB) |

Before → after per cluster (only Region 1 clusters move; all Region 2/3 and
carried clusters are unchanged from the table above):

| Cluster | Before | After | Δ |
|---|---:|---:|---:|
| british_columbia | 1,032 | 1,032 | 0 (shard rows deduped by id) |
| caltrans_d10 / d11 / d12 | 153 / 315 / 369 | same | 0 (shard rows deduped by id) |
| **colorado** | 0 | **987** | **+987** |
| **florida** | 0 | **3,669** | **+3,669** |
| **minnesota** | 0 | **1,515** | **+1,515** |
| **new_york_511** | 0 | **1,855** | **+1,855** (2,815 shard − 960 location-deduped vs `nyc_dot`) |
| nyc_dot | 962 | 962 | 0 |
| all other clusters (FI/HK/NSW/ES/NO/NL/QLD/FR/SG/TW) | — | — | 0 |
| **Total** | **11,526** | **19,552** | **+8,026** |

By kind, the additions are `fl511_jpeg` 3,669, `ny511_snapshot` 1,855,
`mn511_snapshot` 1,515 and `cotrip_snapshot` 987.

### Smoothness spot-check at 19,552 (service off — direct function calls)

Same in-process method as the audit above (`read_jsonl`, `validate_rows`,
catalogue injected into `RadarState`, `OVERLOOK_LIVE=0`; host load ~5.3–5.6,
so wall-clock numbers are pessimistic). No pagination/bbox endpoint exists
in the server, so paginated/bbox rows are the equivalent filter+slice scans.

| Path | Median | Range (5 runs) | Notes |
|---|---:|---:|---|
| Catalogue JSONL load (`read_jsonl`, 19.1 MB decimal) | 2,166 ms | 1,632–3,203 ms | Startup/merge only |
| Catalogue validate (`validate_rows`) | 138 ms | 134–148 ms | Offline tooling only |
| Cluster filter scan (`florida`) | 16 ms | 14–17 ms | 3,669 hits |
| Paginated query (filter `new_york_511` + page of 100 @ offset 1000 + `camera_public` page) | 18 ms | 17–19 ms | Equivalent in-process scan; no endpoint yet |
| Bbox scan (Florida box) | 20 ms | 17–22 ms | 3,669 hits |
| `GET /api/cameras` equivalent (all, unpaginated `camera_public` × 19,552) | 1,652 ms | 616–1,936 ms | ~20.9 MB JSON if encoded — still do not serve unfiltered at globe level |
| `clusters_public` | 15 ms | 14–21 ms | Linear |
| `overview()` (one-pass, incl. its internal `snapshot()` render) | 1,145 ms | 1,106–1,147 ms (3 runs) | Counts verified: per-cluster sum = 19,552 |

### Tests (final merge)

```bash
nice -n 19 .venv/bin/python tools/harvest_official_cameras.py --validate
# 19552 rows; VALIDATION OK
nice -n 19 .venv/bin/python -m pytest \
  tests/test_global_cameras.py tests/test_feed_registry.py tests/test_ui_views.py
# 29 passed in 2.36s
```
