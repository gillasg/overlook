# Catalogue wiring QA — 2026-12-10

Goal: every valid row in `data/camera_catalog.jsonl` is served by `/api/cameras`,
mappable rows become clickable beacons, and the status pill states the served count.

## Served counts

| Metric | Before | After |
|---|---|---|
| `/api/overview.camera_total` (pill) | 2,124 | **19,598** |
| `/api/cameras` total | 2,124 | **19,598** |
| Catalogue clusters | 11 | 28 |
| `catalog_total` (raw JSONL rows) | 19,552 (advertised only) | 19,552 |
| `catalog_served` | n/a | **19,552** (every valid row) |

Loader report (`/api/overview.catalog`):

```json
{"rows": 19552, "loaded": 17474, "skipped": 2078, "reasons": {"duplicate_id": 2078},
 "with_coordinates": 17474, "without_coordinates": 0, "matched_existing": 2078,
 "clusters": 17, "elapsed_ms": 1095}
```

Skip reasons: all 2,078 skips are `duplicate_id`, matching the keyless global catalogue
(Hong Kong TD, Finland Digitraffic, Transport for NSW) already served under those ids.
No invalid rows: every admitted row has verified-live source, JPEG URL and coordinates.

Final registry = 46 config anchors + 2,078 global catalogue + 17,474 file catalogue.

## Latency (10–12 requests each, live service on :8085)

| Endpoint | Before p50 / p95 | After p50 / p95 |
|---|---|---|
| `/api/overview` | 90.9 / 101.6 ms | **40.6 / 44.0 ms** |
| `/api/cameras` (default) | 625.3 / 701.3 ms (2,124 rows, 2.16 MB) | **163.0 / 282.9 ms** (1,000-row page, 1.10 MB) |
| `/api/cameras?limit=1000` | n/a (limit capped at 200) | 164.3 / 455.8 ms |
| `/api/cameras?q=Broadway&limit=8` | n/a | 51.9 / 84.6 ms |
| `/api/clusters/florida?limit=1000` | n/a | 170.9 / 203.8 ms |
| `/api/clusters/netherlands_rws` | n/a | 19.5 / 77.1 ms |

RSS: 922 MB before → 1,012 MB after (~90 MB for 17.5k camera records + polygons).
`/api/overview` got faster because `snapshot()` no longer serialises every camera;
the tally uses one batched live-frame set and treats verified catalogue rows as live
when on-demand snapshot fetch is enabled.

## Live verification

`verify.json`: pill count 19,598; `catalog_total` 19,552; `catalog_served` 19,552;
status `live 19,566 / degraded 32` (the 32 are config anchors without a fresh frame).
On-demand frames returned JPEG for a new city (`nl-10` Leiden, 4.9 KB),
a Florida camera (`fl-10-3344`, 52 KB) and the PNG-upstream NY 511 row
(`ny511-34185`, 11.9 KB, converted to JPEG).

## Headless Playwright QA

`qa.json` — all checks pass, zero page/console errors, zero failed resources.

- `status_pill_served`: "19,598 cams · 3 tripwires" (equal to `/api/overview.camera_total`).
- `search_placeholder`: "Search 19,598 cameras, cities, or actions..."
- `palette_lists_catalog_camera` / `catalog_camera_opens`: "A4 Leiden" from the newly
  loaded `netherlands_rws` city opens its camera card.
- `catalog_city_beacons_mappable`: 24/24 cameras map-eligible.
- `large_city_all_pages_served`: Florida loads all 3,669 cameras through 4 pages;
  `large_city_beacons_mappable`: 3,669/3,669.
- Screenshots: `01-world.png`, `02-palette.png`, `03-city.png`,
  `04-catalog-camera.png`, `04-camera.png`, `05-details.png`,
  `06-global-camera-search.png`, `07-florida-catalog.png`.
