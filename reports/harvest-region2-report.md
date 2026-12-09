# Overlook Regional Harvest 2 — shard report (UK / EU / Nordics / Australia)

**Shard:** `reports/harvest-region2.jsonl` — 2,937 live-verified cameras, one per line,
in the existing catalogue schema (`ingest.global_cameras._snapshot_cam` row keys plus
`source.verified_at` / `source.probe`, same convention as the region-1 harvester).
This shard only; the global harvester owns the merge into the main catalogue.
**Harvester:** `scripts/harvest_region2.py` (re-runnable, polite, checkpointed).
**Run:** 2026-12-10 (local), sequential single worker, `nice -n 19`, zero GPU.
Start-of-run host load1m was 5.3 (>5 gate) with 8.4 GB RAM available; work proceeded
as HTTP-only single-worker probing under the load gate (the script's gate defers
while load1m >= 5 for up to 10 min on re-runs). No credentials were used or guessed;
no Shodan/private cameras were touched. Official operator inventories only.

## Verified counts by country (shard rows after dedupe)

| Country | Cluster | Kind | Advertised | Candidates | Media-verified | Shard rows |
|---|---|---|---:|---:|---:|---:|
| ES (Spain) | `spain_dgt` | `dgt_jpeg` | 1,899 | 1,899 | 1,882 | **1,875** |
| NO (Norway) | `norway_vegvesen` | `vegvesen_jpeg` | 926 cameras / 808 sites | 894 | 894 | **886** |
| AU (Queensland) | `queensland` | `qldtraffic_jpeg` | 137 | 137 | 137 | **137** |
| NL (Netherlands) | `netherlands_rws` | `rws_jpeg` | 26 | 26 | 24 | **24** |
| FR (Lyon)* | `france_lyon` | `lyon_criter_jpeg` | 15 | 15 | 15 | **15** |
| DE, UK, IT, SE, DK, PL, AU-VIC/WA/SA/TAS/ACT/NT | — | — | see honest-zero list | — | — | **0** |

Total shard rows: **2,937** (all `image/jpeg` sniff-verified, `verified_at=2026-12-10`).

\* France: see national note below — the 15 rows are the official Métropole de Lyon
CRITER inventory, included because France's national DIR camera layer has no
statically resolvable keyless inventory endpoint in this pass.

Dedupe within the shard (by id, media URL, and rounded-coordinates + normalised
name): ES dropped 7 (duplicate id 3, duplicate URL 1, duplicate location 3);
NO dropped 8 (location). AU-QLD note: Queensland was also harvested by the
region-1/global merge already on `origin/main` (commit `1d83bc9`); identical
image URLs dedupe at merge time, so net-new from this shard for QLD is ~0.
Finland and NSW were **not** re-harvested: both are already in the main
catalogue (812 Fintraffic stations, 253 TfNSW cameras).

## Sources that yielded rows (method per source)

- **ES — DGT (Dirección General de Tráfico)**, ArcGIS FeatureServer
  `CamarasDGT` (the DGT open-data publication linked from `nap.dgt.es`):
  all 1,899 features queried with operator `latitud/longitud` + `imagen` URL;
  images refresh hourly at the operator (`fps=1/3600`); 17 images failed the
  live sniff. Excludes País Vasco/Cataluña per the operator's own scope note.
- **NO — Statens vegvesen**, public `road-weather-and-view.atlas.vegvesen.no`
  `weather-information/measurement-sites` API (the backend of the official
  Vegvesen trafikk map, layer `ctv`; the legacy `webkamera.atlas` pages are
  retired but `kamera.atlas.vegvesen.no/api/images/{id}` still serves stills):
  808 sites / 926 cameras; 32 cameras skipped because the **operator status is
  not OK** (EXPIRED etc. — an expired camera can still serve a frozen frame, so
  operator status wins); remaining 894 all sniff-verified; 8 location-dupes dropped.
  HLS `videoUrl` (where present) is stored in `source.video_url` as a bonus field.
- **NL — Rijkswaterstaat (RWS Verkeersinfo)**, `api.rwsverkeersinfo.nl/api/cameras/`:
  26 public cameras with operator lat/lon + INMOVES snapshot/stream URLs;
  snapshots require the public site referer (`https://www.rwsverkeersinfo.nl/`),
  which the harvester sends; 24 verified, 2 returned `200 image/jpeg` headers
  with empty bodies (excluded). ~3,000 further RWS cameras are internal-only
  (traffic-centre monitoring) and are not public — only these 26 are published.
- **AU-QLD — QLDTraffic (Queensland TMR)**, `data.qldtraffic.qld.gov.au/webcameras.geojson`:
  137/137 verified (direction parsed to heading where the operator publishes it;
  the only heading-known rows in this shard). Overlaps the region-1/global merge — see above.
- **FR-Lyon — Métropole de Lyon CRITER**, Grand Lyon WFS
  (`pvo_patrimoine_voirie.pvocameracriter`, the data.gouv.fr dataset): 15/15 verified.

## Key-gated / unreachable / honest-zero sources (nothing padded)

| Country / state | Status | Exact reason (probed 2026-12-10) |
|---|---|---|
| **SE** Sweden | **Key-gated** | Trafikverket open API (`api.trafikinfo.trafikverket.se/v2/data.json`, object `TrafficCamera`) requires a personal API key. The official web map embeds its own site key in the page; that key was **not** used or copied into the harvester. |
| **UK** Traffic England / National Highways | Unreachable inventory | `trafficengland.com` now redirects to the National Highways corporate site (the camera map site was retired in June 2026; public tooling notes the image host `public.highwaystrafficcameras.co.uk/cctvpublicaccess/images/{id}.jpg` still serves, but no official keyless inventory with coordinates was found). Unofficial mirrors were excluded under the official-only rule. TfL JamCams remain rejected as before (regenerated 11 s clips, not live). |
| **FR** national (DIR / Bison Futé) | Unresolved endpoint | Bison Futé's own map JS loads a national camera layer (`.../camerasOL6/camerasOL6.json`, DIR + AutoroutesTrafic gestionnaires), but its data base URL/date template is runtime-configured and not statically resolvable; the data.gouv.fr national dataset ("État de circulation…") carries speeds/counts, no cameras. Lyon CRITER WFS (above) is the FR contribution this pass. |
| **DK** Denmark | Unresolved endpoint | Vejdirektoratet Trafikkort has a WEBCAM category with an appspot image proxy (`trafikkort-prod.appspot.com/rest/webcam/getimage/…webcam.trafikken.dk/webcam/…`), but the geojson layer name is not statically resolvable in the bundle and `webcam.trafikken.dk` returns 403 direct. 0 rows this pass. |
| **IT** Italy | Unreachable from VPS | Autostrade per l'Italia webcam page: 403 (WAF). ANAS VAI (`vai.stradeanas.it`): HTTP 500 / connect timeout; ANAS fullscreen map timed out. No ArcGIS camera service found for ANAS/Autostrade. |
| **PL** Poland | Unreachable from VPS | GDDKiA camera-map hosts sit behind an Incapsula bot wall (JS challenge shell, no data) from this egress. |
| **DE** Germany | Published zero | Official Autobahn API (`verkehr.autobahn.de/o/autobahn/{road}/services/webcam`, docs at `autobahn.api.bund.dev`): all **105 roads probed, 0 webcams currently published**. Builder included so re-runs pick cameras up if republished. |
| **AU-VIC** | No public inventory | VicTraffic/Transport Victoria: TOC CCTV is internal staff tooling (1,600+ cameras incl. stakeholders); no keyless public camera inventory/API is exposed by the current site (bundled JS contains no camera service URL). |
| **AU-WA** | Retired layer | Main Roads WA TravelMap config (`/Home/GetMapConfiguration`) lists no camera layer; its ArcGIS MapServer exposes only RestAreas. Legacy `trafficam.mainroads.wa.gov.au` no longer resolves. |
| **AU-SA / TAS / ACT / NT** | WAF 403 | Operator sites return 403 (Cloudflare-style bot wall) from this VPS egress. TAS publishes individual camera JPEG pages but no reachable operator-coordinates inventory; no URLs were guessed. |
| **FI / AU-NSW** | Already in main catalogue | Finland Fintraffic (812 stations) and TfNSW Sydney (253) are in `data/global_catalog.json`; not re-harvested to avoid duplicates. |

## Methods (re-runnable prober)

- Sequential single worker; `timeout=10s` per media probe; small GET reading at
  most 8 KiB; accept = HTTP 200 **and** (JPEG `\xff\xd8` / PNG / `#EXTM3U` magic,
  or `image/*` content-type with ≥1,000 bytes read). One retry with 1 s backoff.
- Polite 0.05 s delay between probes; per-source verification cache
  (`/tmp/opencode/region2-cache/verify-{source}.json`, checkpointed every 50
  probes) so interrupted runs resume per source: `--only {fr,nl,qld,no,es,de,all}`.
- Load gate: defers while `/proc/loadavg` 1-min ≥ 5 (30 s poll cycles, ≤10 min),
  then proceeds HTTP-only with 1 worker. Runs were executed `nice -n 19` in
  foreground chunks per source.
- Dedupe within shard by camera id, media URL, and (lat/lon rounded to 5 dp +
  normalised name). FOV polygons/geometry use the existing
  `ingest.global_cameras.ground_polygon` (closed ring; heading-known only where
  the operator publishes a direction — QLD in this shard).
- Validation (offline): `scripts/harvest_region2.py --validate` →
  `VALIDATION OK` (2,937 rows; unique ids/URLs; closed polygons; `verified_live`
  and `verified_at` present on every row).

## Files

- `reports/harvest-region2.jsonl` — shard (2,937 rows)
- `reports/harvest-region2-report.md` — this report
- `scripts/harvest_region2.py` — re-runnable prober (+ `--validate` mode)
