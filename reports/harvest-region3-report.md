# Overlook Regional Harvest 3 — shard report

Shard only: this harvest did not edit `data/global_catalog.json`. Rows are in
`reports/harvest-region3.jsonl`, one camera per line, in the existing global
catalog camera schema (verified by key-set comparison against
`data/global_catalog.json` rows, plus `source.verified_at` / `source.probe`
stamped on harvested rows). Harvester: `scripts/harvest_region3.py`.

Harvest date (UTC): 2026-12-09. Every row below passed a live ranged GET
(first 8 KiB) with media sniffing (JPEG/PNG/GIF/M3U8/MJPEG multipart) during
this harvest. No credentials were guessed, no HTML/captcha was bypassed, and
no non-official or private cameras were probed.

## Verified counts (final shard: 4,887 rows)

| Country | Source | Candidates probed | Verified rows in shard |
|---|---|---:|---:|
| Japan (JP) | MLIT Road Information Provision System | 1,237 | 1,237 |
| Taiwan (TW) | Highway Bureau, MOTC — open-data CCTV XML (`VideoImageURL` snapshots) | 2,364 | 2,353 |
| Taiwan (TW) | Freeway Bureau, MOTC — THB app freeway feed (sibling JPEG; 1 MJPEG fallback) | 1,293 attempted, 617 skipped (host down) | 1,289 |
| Singapore (SG) | LTA via data.gov.sg Traffic Images API | 8 | 8 |
| Korea (KR) | ITS / UTIC / TOPIS | 0 kept | 0 (key-gated, see below) |
| India (IN) | Delhi TP / Bengaluru TMC / TGICCC / NHAI | 0 kept | 0 (no keyless public media inventory found) |
| Malaysia (MY) | LLM (Malaysian Highway Authority) | 0 kept | 0 (captcha-gated) |
| Thailand (TH) | Dept. of Highways traffic portal | 0 kept | 0 (JS-map only) |
| Indonesia (ID) | Jasa Marga | 0 kept | 0 (app-gated; host TLS failure) |
| Philippines (PH) | MMDA | 0 kept | 0 (403 from harvest host) |
| Vietnam (VN) | DRVN | 0 kept | 0 (DNS failure; none identified) |

By `source.kind`: `tw_thb_jpeg` 2,353 · `tw_freeway_jpeg` 1,288 ·
`tw_freeway_mjpeg` 1 · `jp_mlit_jpeg` 1,237 · `sg_lta_jpeg` 8.

Japan by MLIT regional bureau (`source.bureau_code`): 81 Hokkaido 116 ·
82 Tohoku 27 · 83 Kanto 169 · 84 Hokuriku 162 · 85 Chubu 183 · 86 Kinki 188 ·
87 Chugoku 155 · 88 Shikoku 21 · 89 Kyushu 211 · 90 Okinawa 5.

## Sources probed, per country

### Japan — MLIT (kept); JARTIC / NEXCO (not kept)

- Kept: `road-info-prvs.mlit.go.jp` image-list pages
  `spImageList_<bureau>_1.html` for bureaus 81–90 (80 and 91 probed → 404).
  Each list block gives prefecture code, road section, place name, observation
  time and camera code. The full-size image is the non-thumbnail sibling of
  the listed `s_…jpeg`. All 1,237 listed cameras verified.
- Not kept: JARTIC road-image provision is a corporate request-return service
  for businesses (official service page), not a keyless public inventory.
  NEXCO East homepage probed (HTTP 200, no keyless camera inventory in static
  HTML); expressway-camera access is session/app based and was not bypassed.

### Taiwan — Highway Bureau + Freeway Bureau, MOTC (kept)

- Kept: `cctv-maintain.thb.gov.tw/opendataCCTVs.xml` (MOTC Highway Bureau):
  2,364 cameras with `VideoImageURL` single-JPEG snapshots, lat/lon, road and
  milepost. 11 candidates were dropped by the specified within-shard dedupe
  (same name + rounded location as an already-kept row), leaving 2,353.
- Kept: `thbapp.thb.gov.tw/services/cctv/freeway` (Freeway Bureau feed
  surfaced by the THB app): 1,910 cameras. For the four published
  host/path MJPEG pairs only, the same-host single-JPEG sibling path was
  probed (1,288 verified as JPEG; 1 camera verified via its MJPEG stream
  after the sibling returned an error). 617 cameras on
  `cctvs.freeway.gov.tw` were skipped by the per-host circuit breaker after
  repeated timeouts on both sibling and MJPEG URLs from this harvest host
  (host-down for this run, not asserted dead generally). 4 attempted
  freeway cameras failed verification (2 timeouts on the down host before
  the breaker opened, 1× HTTP 400, 1× HTTP 404) and are not in the shard.
- Unreachable alternative (same Freeway Bureau cameras): the TISVCloud
  `history/motc20/CCTV.xml` table timed out from this harvest host; the THB
  app feed above was used instead. The TDX programme requires a registered
  API key and was not used.

### Singapore — LTA via data.gov.sg (kept)

- Kept: `api.data.gov.sg/v1/transport/traffic-images` returned 8 cameras
  (LTA currently publishes only the Woodlands/Tuas checkpoint set through
  this API), all 8 verified JPEG with published lat/lon.
- Note: data.gov.sg re-hosts each image under a fresh UUID filename per API
  fetch, so `source.image_url` values rotate. Re-resolve by `camera_key`
  (LTA `camera_id`) from the API; `source.page_url` is the dataset page.

### Korea — key-gated / JS-only (0 kept)

- ITS Korea (MOLIT) `NCCTVInfo`/`NCCTVImage` Open APIs require a registered
  `apiKey` (official API page: apiKey is a required parameter, error 4005 =
  auth key error). Calls from this harvest host also timed out (HTTPS and
  the documented :8081 HTTP sample endpoint). No key was guessed or used.
- UTIC (police) open-data CCTV requires an application and issued auth key
  per its official guide. Not used.
- Seoul TOPIS CCTV map page probed (HTTP 200): JS map application with no
  static media inventory in the served HTML; not harvested.

### India — no keyless public media inventory identified (0 kept)

- Delhi Traffic Police site probed (HTTP 200): publishes enforcement-camera
  location lists; no public live-media inventory was found in the served
  pages. Bengaluru Traffic Police TMC and Telangana TGICCC official pages
  describe large internal control-room camera networks (not public feeds).
  NHAI homepage probed (HTTP 200) with no public camera portal/inventory
  found. No Indian rows are claimed; this is a "none identified keyless
  public" result for this harvest, not a claim that no feeds exist.

### SEA — Malaysia / Thailand / Indonesia / Philippines / Vietnam (0 kept)

- Malaysia (LLM): `llm.gov.my/awam/cctv1` — the highway CCTV browser requires
  reCAPTCHA verification (POST verify flow) before camera data is served;
  a direct `?highway=` GET returned the HTML page, not JSON. Captcha-gated;
  not bypassed.
- Thailand (DOH): `highwaytraffic.go.th` redirects to the legacy
  `DOHWeb/Home.aspx` JS map; the static HTML probe contained no CCTV media
  inventory or links. JS-only; not harvested.
- Indonesia (Jasa Marga): official material routes live CCTV through the
  Travoy/JID apps (app-gated). The `jasamarga.com` probe failed TLS
  certificate verification from this host. 0 rows.
- Philippines (MMDA): `mmda.gov.ph` returned HTTP 403 to this harvest host
  (homepage and traffic page). Unreachable; 0 rows.
- Vietnam (DRVN): `drvn.gov.vn` did not resolve from this harvest host; no
  keyless public camera inventory was identified on official portals
  searched. 0 rows.

## Honest geo / URL caveats (by design, not padded)

- Japan: the MLIT list pages publish **no per-camera coordinates**, so
  `lat`/`lon` are `null` and `camera_fov_polygon` is `null` for all 1,237 JP
  rows. The bureau-center point on each page is not a camera location and
  was deliberately not used. JP image URLs also sit under a timestamped
  directory that rotates roughly every 10 minutes: re-resolve the current
  URL from `source.page_url` (the bureau list page) by `source.camera_key`;
  each row's `source.probe` records the exact URL and time verified.
- Singapore: image URLs rotate per API fetch (see above); re-resolve by
  `camera_key`.
- Taiwan: lat/lon are as published by MOTC. Heading is set only where the
  Highway Bureau XML publishes `RoadDirection`; otherwise
  `heading_known: false` (with the existing snapshot schema's `heading_deg: 0`
  placeholder).
- FPS values are the existing snapshot-schema defaults (0.2) except the one
  MJPEG row (1.0); cadence is the operator's and is not claimed precisely.

## Method (re-runnable: `scripts/harvest_region3.py`)

- Inventories fetched once per source; every candidate verified with a
  ranged GET capped at 8 KiB, 8 s timeout, one retry with backoff, status
  200/206 plus payload sniff (JPEG/PNG/GIF/M3U8, or MJPEG multipart
  containing JPEG frames). At most 2 probe workers.
- Load gate: probing defers in 30 s cycles while load1 ≥ 5 or MemAvailable
  < 2.5 GB (the gate engaged at harvest start, load1 5.33, and cleared
  before each chunk). Per-host circuit breaker opens after 3 consecutive
  timeouts.
- Verdicts are checkpointed to an append-only local cache
  (`reports/.harvest-region3-cache.jsonl`, not committed) with a 12 h TTL,
  so interrupted foreground chunks resume; final shard rows are rebuilt
  from cache verdicts and strictly deduped by id, media URL, and
  name+rounded-location.
- Validation: `scripts/harvest_region3.py --validate` (offline) checks the
  shard schema, HTTPS media URLs, `verified_live`, lat/lon consistency and
  dedupe. Result for this shard: PASS, 4,887 rows.
- Re-run examples:
  `python scripts/harvest_region3.py --source jp-mlit --limit 400`,
  `python scripts/harvest_region3.py --source tw-freeway`,
  `python scripts/harvest_region3.py --validate`.
