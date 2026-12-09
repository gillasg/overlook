# Overlook Global Official Public Camera Harvest — 2026-12-10

Official-public-feed harvest only: government DOT / 511 / city / transport-agency
portals whose camera inventories and media URLs are publicly published. No
Shodan/private/unsecured feeds, no credential guessing, no paywall bypass, no
fabricated keys. The Overlook service was not touched or restarted; this is
catalogue work only (`config/clusters.json` and `ingest/global_cameras.py` are
unchanged).

## Result: 2,124 → 7,508 verified cameras

| Scope | Before | After |
|---|---:|---:|
| Curated clusters (`config/clusters.json`) | 46 | 46 (unchanged) |
| Global snapshot catalogue | 2,078 | 7,462 |
| **Repo total (deduped)** | **2,124** | **7,508** |

Net new verified cameras: **+5,384** — main harvest +2,965, regional-shard merge
+2,419. Overlaps with the curated clusters (16 Caltrans D11/D12 cameras, 14 NYC
DOT cameras) were excluded from the new rows so nothing is double-counted.

Deliverables in this commit:

- `data/camera_catalog.jsonl` — 7,462 rows, 7.0 MB, one camera per line in the
  exact `ingest.global_cameras._snapshot_cam` schema (`id`, `name`, `operator`,
  `cluster`, `source{kind,image_url|static_url,page_url,fps,verified_live,
  verified_at,probe,…}`, `lat`, `lon`, `heading_deg`, `heading_known`,
  `fov_deg`, `camera_fov_polygon`, `tier`, `dynamic`).
- `tools/harvest_official_cameras.py` — re-runnable polite harvester/validator.
- This report.

## Method and load gate

- Sequential single-prober, 10 s timeouts, first 8 KB of each media GET sniffed
  (JPEG/PNG magic, `#EXTM3U`, or `image/*` with ≥1 KB), small polite delay,
  per-source verification cache so interrupted runs resume. A row enters the
  catalogue only after its own media URL verifies live; dead/blocked candidates
  are counted in the failures table below, never padded in.
- Run from the Oracle host wrapped (`nice -n 19 taskset -c 1`,
  `OMP_NUM_THREADS=1`) after `uptime`/`free` checks (load1m 1.2–3.1 of the 5.0
  gate, ≥8 GB RAM available); foreground chunks of ≤540 s. No visible browser
  windows anywhere.
- Carried-over sources (Finland/Hong Kong/NSW) were re-fetched fresh today and
  spread-sample re-verified (5/5 images per source); their rows keep the
  original 2026-12-09 `verified_at` from `docs/feed-registry.md`.
- Regional shards (`reports/harvest-region1/2/3.jsonl`, left untouched) were
  schema-validated row-by-row and dedupe-merged at finalize; see Shard merge.

## Verified per region (after, global catalogue)

| Region / cluster | Cameras |
|---|---:|
| British Columbia, Canada (`british_columbia`) | 1,032 |
| California D10 / D11 / D12 (`caltrans_d10/11/12`) | 153 / 315 / 369 |
| NYC DOT (`nyc_dot`) | 962 |
| Finland (`finland_*`, carried) | 812 |
| Hong Kong (`hong_kong`, carried) | 1,013 |
| Sydney/NSW (`sydney`, carried) | 253 |
| Norway Vegvesen (`norway_vegvesen`, shard 2) | 917 |
| Taiwan Highway Bureau (`taiwan_highway_bureau`, shard 3) | 1,452 |
| Queensland (`queensland`) | 137 |
| Netherlands RWS (`netherlands_rws`, shard 2) | 24 |
| Lyon CRITER (`france_lyon`, shard 2) | 15 |
| Singapore LTA (`singapore_lta`, shard 3) | 8 |
| **Total** | **7,462** |

## Main-harvest sources (this worker)

| Source | Inventory (advertised) | Verified kept | Notes |
|---|---:|---:|---|
| Caltrans D10+D11+D12 static JPEGs | 900 | 837 | District JSON `cwwp2.dot.ca.gov`; D01–D09 still HTTP 500. HLS `stream_url` stored, probe is the static-JPEG sniff. 16 cluster cameras excluded as overlaps. |
| DriveBC highway cams | 1,073 | 1,029 (+3 via shard 1 = 1,032) | `is_on` + not `marked_stale` filter at harvest time. Honest cadence: per-camera `update_period_mean_s` (~10–14 min) stored in `source`; `fps` reflects it. This replaces the earlier registry rejection with per-camera stale-flag filtering. |
| NYC DOT GraphQL (`webcams.nyctmc.org/cameras/graphql`) | 976 | 962 | Official web-UI endpoints (`cameras` markers + `camerasPageable` names); image `…/api/cameras/{uuid}/image` verified per camera. 14 Times-Square cluster UUIDs excluded. |
| QLDTraffic webcams GeoJSON | 137 | 137 | `data.qldtraffic.qld.gov.au/webcameras.geojson` (URL published in the agency's own `settings.js`). |
| Finland Digitraffic / Hong Kong TD / TfNSW (carried) | 812 / 1,013 / 253 | 812 / 1,013 / 253 | Fresh inventories today, counts unchanged, sample 5/5 live each. |

## Shard merge (regional leaves, deduped at finalize)

Shard files were merged with
`tools/harvest_official_cameras.py --merge-shards reports/harvest-region1.jsonl reports/harvest-region2.jsonl reports/harvest-region3.jsonl`
after per-row schema/verification validation (0 invalid rows in all three):

| Shard | Rows | Added to catalogue | Deduped out | New sources added |
|---|---:|---:|---:|---|
| region1 (US/Canada) | 1,007 | 3 | 1,004 DriveBC duplicates of main harvest | — (see pending note) |
| region2 (UK/EU/AU) | 1,093 | 956 | 137 QLDTraffic duplicates | Norway Vegvesen 917, Rijkswaterstaat NL 24, Lyon CRITER 15 |
| region3 (JP/KR/TW/IN/SEA) | 1,461 | 1,460 | 1 location duplicate (second pass) | Taiwan Highway Bureau (THB XML) 1,452, Singapore LTA 8 |

Region 3's shard grew from 508 to 1,461 rows (all Taiwan THB) while this worker
was finalizing; the merge was re-run and picked up the additional 952 verified
rows. Shard row counts above are as of the final merge.

Pending-shard note: at merge time the region-1 shard file contained its DriveBC
rows only, while `reports/harvest-region1-report.md` lists COtrip/511x-CO,
511MN, 511NY, FL511 ArcGIS and NCDOT ArcGIS sources in progress (it found the
511x `/cameras/map-features` endpoint this worker's probes did not). When the
final region-1 shard lands, re-run the merge command above; it is idempotent
(already-merged rows dedupe out by id/URL). Region-2/3 report files were not yet
in the repo at merge time. Singapore LTA (8) carries the previously recorded
cadence caveat in `docs/feed-registry.md`; it was merged on its shard probe.

## Failures, blocked and key-gated (probed, excluded — not in catalogue)

| Source | Result |
|---|---|
| Caltrans D01–D09 | Inventory JSON HTTP 500 (all nine districts). |
| Taiwan MOTC/TDX city CCTV | Metadata returned keyless at first, then HTTP 429 anonymous rate-limit; Taipei `hls.bote.gov.taipei` streams time out from datacenter egress. Sustained use needs the free TDX registration → **KEY-REQUIRED** section below. (THB XML feed via shard 3 is separate and verified.) |
| Québec 511 WFS (`infos_cameras`, 683) | Official GeoJSON metadata verified, but player pages return 403 (bot wall) from this egress; no stream could be sniff-verified. |
| Alabama ALDOT ArcGIS (556) | Inventory verified; `api.algotraffic.com` images behind Incapsula 403, sampled HLS 404. |
| Ontario MTO trafficcameras.kml | Connection reset by peer on repeated tries. |
| Brisbane City Council ODS (310) | Locations-only inventory; no media URL published in the dataset. |
| CastleRock 511x CO/MN/NY (this worker) | Official `configs/main.json` found (`api-511x-*.carsprogram.org/cameras`), but bare/bbox calls returned only `{"healthy":true}` in this time-box; AZ/WI configs 403. Region 1 later found `/cameras/map-features` — pending its shard. |
| OHGO (Ohio) | `publicapi.ohgo.com` candidate paths all 404. |
| Iowa 511 | GraphQL app; camera query shape not documented keylessly in time-box. |
| VA/MO/TN/MD/NJ/FL/GA/SC/AR 511s, Oregon TripCheck, TxDOT, Transport Scotland, Utah UDOT | HTTP 403 / WAF / connection reset from datacenter egress (SPA shells or bot walls); no keyless inventory reachable to verify. Kansas/Alabama DNS failures and Oklahoma read timeouts at probe time; Indiana TLS SNI failure. |
| UK Traffic England / National Highways | `trafficengland.com` now redirects to nationalhighways.co.uk; camera-feed paths 404. data.gov.uk lists only local-council CSV location datasets. |
| Germany Autobahn webcam service | HTTP 200 but empty `webcam` lists for all eight autobahns probed (A1/A2/A3/A6/A7/A8/A9/A61). |
| Spain DGT infocar | HTTP 502 on the candidate endpoint. |
| Norway (this worker) | Guessed paths 404 — resolved instead by shard 2 (Vegvesen, 917 verified). |
| Korea ITS CCTV | Key-required national API; endpoint also timed out unauthenticated. |
| NZTA Journeys (NZ) | Candidate camera endpoints 404/400 (see registry). |
| VIC/WA/SA CKAN portals | `package_search` returned non-JSON; BC/Ontario/Québec covered via DriveBC/WFS results above. |

### KEY-REQUIRED (publicly listed free-key paths; no keys used or fabricated)

WSDOT Highway Cameras (agency access code), 511PA, MassDOT (portal token),
Minnesota 511 developer API key, Korea ITS / data.go.kr key, Taiwan TDX
(sustained use), Windy Webcams (`x-windy-api-key`). Entries for these systems
are deliberately absent from the catalogue until a keyed, documented harvest
is run.

## Tests

```bash
.venv/bin/python tools/harvest_official_cameras.py --validate
# 7462 rows; VALIDATION OK (exact schema keys, unique ids/media URLs,
# closed FOV polygons, verified_live + verified_at on every row)

.venv/bin/python -m pytest tests/test_global_cameras.py tests/test_feed_registry.py -q
# 20 passed
```

Re-run the harvest (resumes from the verification cache):

```bash
.venv/bin/python tools/harvest_official_cameras.py
.venv/bin/python tools/harvest_official_cameras.py --merge-shards reports/harvest-region1.jsonl reports/harvest-region2.jsonl reports/harvest-region3.jsonl
.venv/bin/python tools/harvest_official_cameras.py --validate
```

Follow-up (not in this commit): wire the new `source.kind` values into
`ingest/global_cameras.py` (`snapshot_url`, cadence windows, cluster metadata)
so the live UI serves them; until then the catalogue file is the verified
record. The 7.0 MB JSONL is committed as-is (one camera per line, diffable);
split by cluster if it grows past roughly 20 MB.
