# Overlook Region 1 Harvest Report — US State DOT/511 + Canada Provincial Cameras

Shard harvester 1 of the global official-camera harvest. Output shard:
`reports/harvest-region1.jsonl` (one live-verified camera per line, existing
catalogue schema). Harvest script: `scripts/harvest_region1.py`
(re-runnable, polite, checkpointed). This shard does not edit the main
catalogue; the global harvester owns the merge.

## Summary

- Verified rows in shard: 10,830
- United States: 9,823
- Canada: 1,007 (British Columbia; all other provinces key-gated/blocked, see below)
- Merge dedupe: 25 rows dropped within shard (1 duplicate media URL,
  24 duplicate location+name); 16 rows dropped as already present in the
  existing catalogue (Caltrans D11/D12 cluster cameras, matched by media URL).
  Final validation reports zero overlap with the existing catalogue.
- Sources with verified rows: Caltrans (CA), DriveBC (BC), COtrip/511x-CO (CO),
  511MN/511x-MN (MN), 511NY/511x-NYSDOT (NY), FL511 ArcGIS (FL). The NCDOT
  ArcGIS inventory was reachable (1,313 advertised) but every snapshot-media
  probe failed (see North Carolina below), so NC contributes 0 verified rows.

## Method

- Official published inventories only: state DOT / 511 agency JSON, GeoJSON,
  ArcGIS FeatureServer and WFS endpoints linked from official agency sites.
  No credential guessing, no keyed developer APIs, no private/Shodan cameras.
- Every candidate media URL live-verified before its row is kept: sequential
  GET, HTTP 200, first 8 KB sniffed (JPEG/PNG/GIF/WebP magic or `#EXTM3U`
  playlist, or `image/*` content type with >= 1 KB body). One retry with
  backoff on transport errors / 429 / 5xx. Rows carry `source.verified_at`
  and `source.probe` (status, content type, sniff, checked_at).
- Polite sequential probing, single worker, small delay between probes,
  per-source verification cache under `/tmp/opencode/overlook-region1-cache`
  so interrupted runs resume. Host load gate: defer while 1-minute load
  >= 5 or available RAM < 2.5 GB.
- Dedupe at merge: within shard by id, media URL and location+name; against
  the existing catalogue (`data/global_catalog.json`, `config/clusters.json`)
  by media URL, id and location+name. Overlaps dropped and counted.
- Schema validation: exact `_snapshot_cam` row keys, unique ids/URLs,
  `source.verified_live=true`, `verified_at` present, closed FOV polygons,
  lat/lon ranges.

## Sources with verified rows

| Source | Agency page | Inventory endpoint | Advertised | Verified (in shard) |
|---|---|---|---:|---:|
| Caltrans districts D01-D12 (CA) | https://dot.ca.gov/ | `cwwp2.dot.ca.gov/data/dXX/cctv/cctvStatusDXX.json` | 900 (D10 156 + D11 324 + D12 420; D1-D9 HTTP 500) | 837 |
| DriveBC (BC) | https://www.drivebc.ca/ | `https://www.drivebc.ca/api/webcams` | 1073 | 1007 |
| COtrip 511x-CO (CO) | https://cotrip.org/ | `https://api-511x-co.carsprogram.org/cameras/map-features` | 991 | 987 |
| 511MN 511x-MN (MN) | https://511mn.org/ | `https://api-511x-mn.carsprogram.org/cameras/map-features` | 1541 | 1515 |
| 511NY 511x-NYSDOT (NY) | https://511ny.org/ | `https://api-511x-nysdot.carsprogram.org/cameras/map-features` | 2920 | 2815 |
| FL511 ArcGIS (FL) | https://fl511.com/cctv | `services.arcgis.com/3wFbqsFPLeKqOlIK/.../FL511_Traffic_Cameras/FeatureServer/0/query` | 4057 | 3669 |
| Quebec MTMD WFS (QC) | https://www.quebec511.info/ | `ws.mapserver.transports.gouv.qc.ca/swtq?...typename=ms:infos_cameras...outputformat=geojson` | 693 | 0 (video windows HTTP 403) |
| NCDOT ArcGIS (NC) | https://drivenc.gov/ | `services.arcgis.com/NuWFvHYDMVmmxMeM/.../NCDOT_Cameras/FeatureServer/0/query` | 1313 | 0 (all media probes connect-timed-out) |

Notes:

- Caltrans districts D01-D09 inventory files returned HTTP 500 during this
  harvest (per-district errors recorded in the run summary); D10-D12 rows
  verified. D11/D12 cameras already present in `config/clusters.json` are
  deduped out at merge.
- Carsprogram (511NY / COtrip / 511MN) rows use the vendor preview snapshot
  as the verified image; the HLS playlist is kept as `source.stream_url`
  where the view is a stream. NYC DOT still-image cameras arrive through
  the 511NY feed (owner `NYC DOT` in the source extra fields).
- FL511 ArcGIS layer repeats camera IDs across views; shard IDs append the
  unique `OBJECTID_1`.

## Jurisdictions probed (all 50 US states + DC + Canada provinces/territories)

Agency landing pages were probed directly (`--probe-pages`: 28 of 64
returned HTTP 200 from this host; the rest were HTTP 403 bot walls,
TLS/connect failures or timeouts, recorded per-page during discovery);
inventory endpoints below were probed during discovery.
No state/province is listed as covered without a verified inventory.

### United States

| State | Agency page | Result |
|---|---|---|
| Alabama | https://www.algotraffic.com/ | No keyless inventory located in probe budget; no rows |
| Alaska | https://511.alaska.gov/ | Key-gated: developer API returns `Invalid Key` without a key; no rows |
| Arizona | https://www.az511.gov/ | Key-gated developer API (`az511.gov/help/endpoint/cameras`); site endpoints HTTP 403 from this host; no rows |
| Arkansas | https://idrivearkansas.com/ | SPA; data endpoint not located in probe budget; no rows |
| California | https://dot.ca.gov/ | Verified rows (Caltrans D10-D12; D01-D09 HTTP 500) |
| Colorado | https://cotrip.org/ | Verified rows (511x-CO map-features) |
| Connecticut | https://newengland511.org/ | Key-gated: NewEngland511 developer API `Invalid Key`; no rows |
| Delaware | https://deldot.gov/ | Official camera page probed; no keyless inventory with coordinates located; no rows |
| District of Columbia | https://ddot.dc.gov/ | Probed (bonus, beyond the 50 states); no rows |
| Florida | https://fl511.com/ | Verified rows (FL511 ArcGIS FeatureServer) |
| Georgia | https://511ga.org/ | Key-gated developer API (`511ga.org/help/endpoint/cameras`); site list endpoints HTTP 403 from this host; no rows |
| Hawaii | https://hidot.hawaii.gov/ | Site HTTP 403 (bot check) from this host; no rows |
| Idaho | https://511.idaho.gov/ | Key-gated: developer API `Invalid Key`; no rows |
| Illinois | https://www.gettingaroundillinois.com/ | Guessed vendor API path 404; no keyless inventory verified; no rows |
| Indiana | https://trafficwise.in.gov/ | Host TLS handshake failure from this host; no rows |
| Iowa | https://www.511ia.org/ | SPA; data endpoint not located in probe budget; no rows |
| Kansas | https://www.kandrive.org/ | Hostname does not resolve from this host; no rows |
| Kentucky | https://transportation.ky.gov/ | Guessed vendor API path 404 (SharePoint); no rows |
| Louisiana | https://www.511la.org/ | Key-gated: developer API `Invalid Key`; no rows |
| Maine | https://newengland511.org/ | Key-gated (NewEngland511 platform); no rows |
| Maryland | https://chart.maryland.gov/ | CHART ArcGIS cameras service HTTP 403 from this host (with referer too); no rows |
| Massachusetts | https://newengland511.org/ | Key-gated (NewEngland511 platform); no rows |
| Michigan | https://www.michigan.gov/mdot | No keyless inventory verified in probe budget; no rows |
| Minnesota | https://511mn.org/ | Verified rows (511x-MN map-features) |
| Mississippi | https://mdottraffic.com/ | Guessed vendor API paths 404; no rows |
| Missouri | https://www.modot.org/ | Guessed vendor API path HTTP 202 empty (bot mitigation); no rows |
| Montana | https://www.511mt.net/ | Guessed vendor API paths 404 (Apache); no rows |
| Nebraska | https://dot.nebraska.gov/ | `nebraska511.org` hostname does not resolve from this host; no rows |
| Nevada | https://www.nvroads.com/ | Key-gated: developer API `Invalid Key`; no rows |
| New Hampshire | https://newengland511.org/ | Key-gated (NewEngland511 platform); no rows |
| New Jersey | https://www.511nj.org/ | Site HTTP 403 from this host; no rows |
| New Mexico | https://www.nmroads.com/ | Guessed vendor API path 404 JSON; no rows |
| New York | https://511ny.org/ | Verified rows (511x-NYSDOT map-features, incl. NYC DOT stills) |
| North Carolina | https://drivenc.gov/ | Inventory verified via NCDOT ArcGIS (1,313 advertised, 1,306 with image URLs) but all snapshot hosts (`*.services.ncdot.gov`) connect-timeout from this host — 0 of 1,306 media probes succeeded; DriveNC site list HTTP 403 and developer API key-gated; no verified rows |
| North Dakota | https://www.dot.nd.gov/ | Guessed vendor API path 404; no rows |
| Ohio | https://www.ohgo.com/ | SPA; data endpoint not located in probe budget; no rows |
| Oklahoma | https://okroads.org/ | Guessed API paths timed out; no rows |
| Oregon | https://www.tripcheck.com/ | TripCheck report pages list still images without coordinates; developer API portal is keyed; no rows |
| Pennsylvania | https://www.511pa.com/ | Developer data-feed terms/keyed access; site list endpoints HTTP 403 (CloudFront) from this host; no rows |
| Rhode Island | https://newengland511.org/ | Key-gated (NewEngland511 platform); no rows |
| South Carolina | https://www.511sc.org/ | Iteris SPA; guessed API paths return the app shell/404; no rows |
| South Dakota | https://www.sd511.org/ | Guessed vendor API paths 404 (Apache); no rows |
| Tennessee | https://smartway.tn.gov/ | Site/API probes HTTP 403 from this host; no rows |
| Texas | https://drivetexas.org/ | DriveTexas developer API is keyed and publishes conditions, not camera feeds; no rows |
| Utah | https://udottraffic.utah.gov/ | Key-gated developer API (key required; no-key probe HTTP 403); no rows |
| Vermont | https://newengland511.org/ | Key-gated (NewEngland511 platform); no rows |
| Virginia | https://511.vdot.virginia.gov/ | New SPA probed (config + bundles); camera data route not located in probe budget, legacy geojson URL now serves the SPA; no rows |
| Washington | https://www.wsdot.wa.gov/ | Key-gated: WSDOT Traveler API requires an access code; no rows |
| West Virginia | https://transportation.wv.gov/ | `511wv.gov` hostname does not resolve; `wv511.org` guessed API HTTP 500; no rows |
| Wisconsin | https://511wi.gov/ | Key-gated developer API (docs); site API probes HTTP 403 from this host; no rows |
| Wyoming | https://www.wyoroad.info/ | WYDOT ArcGIS Live View Cameras layer publishes coordinates/names but no image URLs; camera view pages publish no direct media URL; no rows |

### Canada

| Province / territory | Agency page | Result |
|---|---|---|
| British Columbia | https://www.drivebc.ca/ | Verified rows (DriveBC webcams API) |
| Alberta | https://511.alberta.ca/ | Key-gated: developer API `Invalid Key` without a key; no rows |
| Saskatchewan | https://hotline.gov.sk.ca/ | Key-gated: developer API `Invalid Key` without a key; no rows |
| Manitoba | https://www.manitoba511.ca/ | Key-gated developer API (docs); site endpoints HTTP 403 (CloudFront) from this host; no rows |
| Ontario | https://511ontario.ca/ | Key-gated: `511on.ca/api/v2/get/cameras` returns `Invalid Key`; no rows |
| Quebec | https://www.quebec511.info/ | Official MTMD open-data WFS inventory found (693 cameras advertised, coordinates + HTML video windows); video windows HTTP 403 (Cloudflare) from this host, so no media verified; no rows |
| New Brunswick | https://511.gnb.ca/ | Key-gated developer API (docs: key required); no rows |
| Nova Scotia | https://novascotia.ca/ | Keyed provincial 511 program (no self-serve keyless feed located); no rows |
| Prince Edward Island | https://www.princeedwardisland.ca/ | No keyless camera inventory located in probe budget; no rows |
| Newfoundland and Labrador | https://nl511.ca/ | Key-gated: developer API `Invalid Key`; no rows |
| Yukon | https://511yukon.ca/ | Key-gated: developer API `Invalid Key`; no rows |
| Northwest Territories | https://www.dot.gov.nt.ca/ | No keyless camera inventory located in probe budget; no rows |
| Nunavut | https://www.gov.nu.ca/ | No intercommunity highway camera network; no rows |

## Key-gated sources (developer key required — no credentials guessed)

US: Alaska (511), Arizona (AZ511), Georgia (511GA), Idaho (511), Louisiana
(511LA), Nevada (NV Roads), Pennsylvania (511PA data feeds), Texas
(DriveTexas), Utah (UDOT Traffic), Washington (WSDOT Traveler API access
code), Wisconsin (511WI), and the NewEngland511 platform states
(CT, ME, MA, NH, RI, VT). Canada: Alberta (511 Alberta), Manitoba,
New Brunswick, Newfoundland and Labrador, Nova Scotia, Ontario (511on),
Saskatchewan (Highway Hotline), Yukon (511 Yukon).

## WAF / unreachable sources (probed from this host)

CloudFront/site HTTP 403: Arizona, Georgia, Manitoba, New Jersey,
North Carolina site (ArcGIS inventory used instead, but its snapshot hosts
are unreachable), Pennsylvania, Tennessee, Wisconsin. Other blocks:
Maryland CHART ArcGIS 403, Hawaii DOT 403 bot check, Quebec 511 video
windows 403 (Cloudflare), Indiana TrafficWise TLS failure,
Kansas/Nebraska/West Virginia hostnames unresolvable, Oklahoma timeouts,
Caltrans D01-D09 inventory HTTP 500, NCDOT snapshot hosts
(`cfss/cfts/cfes/cfms/cfas.services.ncdot.gov`) connect-timeout.

## Re-running

```bash
.venv/bin/python scripts/harvest_region1.py                 # all sources, then merge
.venv/bin/python scripts/harvest_region1.py --only colorado # one source (checkpointed)
.venv/bin/python scripts/harvest_region1.py --merge-only    # rebuild shard from checkpoints
.venv/bin/python scripts/harvest_region1.py --validate      # offline schema + dedupe check
.venv/bin/python scripts/harvest_region1.py --probe-pages   # agency landing-page probes
```
