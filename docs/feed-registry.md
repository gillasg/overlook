# Overlook Feed Registry — Live Probe Log

**Last probe:** 2026-12-08 (15:45–16:20 UTC)
**Machine:** workspace VPS, direct egress `169.58.173.247`.
**Rule:** a camera enters `config/clusters.json` only after a real probe. Still images must
change, HLS playlists must decode to moving video, and coordinates must come from the
operator. Unverified or private feeds are never added.

## Egress note (YouTube)

Every YouTube request must leave through `OVERLOOK_SOCKS_PROXY` (the Indian residential
tablet proxy). During this build the tablet was offline (`127.0.0.1:1080` refused
connections; tailnet last seen 8 h earlier), so **no new YouTube IDs were probed**. The
Tokyo Shinjuku and Shibuya clusters keep the YouTube IDs that were live-probed on
2026-12-06 and are still marked `verified_live: true` with their original capture
metadata under `data/samples/*/meta.json`. A datacenter-IP YouTube call was deliberately
not attempted. Re-run `ingest.capture_samples` when the proxy is back to refresh them.

## Accepted: live video (HLS)

| Cluster | Cameras | Source | Probe result | Geometry |
|---|---|---|---|---|
| `caltrans_d12_santa_ana` | 7 | Caltrans District 12 Wowza HLS | 1280×720 / 768×432, 25–30 fps, real segment decode | freeway gantry, `pose-derived`, `verified: false` |
| `caltrans_d11_san_diego` | 9 | Caltrans District 11 Wowza HLS | 1280×1024 / 640×480, 20–30 fps, real segment decode | freeway gantry, `pose-derived`, `verified: false` |
| `shinjuku` | 8 | YouTube HLS (residential proxy) | verified 2026-12-06, 1920×1080 @30 | hand-placed, `pose-derived`, `verified: false` |
| `shibuya` | 4 | YouTube HLS (residential proxy) | verified 2026-12-06, 1920×1080 @30 | hand-placed, `pose-derived`, `verified: false` |
| `times_square` (HD) | 4 | YouTube HLS (residential proxy) | verified 2026-12-06, 1080p @30–60 | hand-placed, `pose-derived`, `verified: false` |

Caltrans district JSON is advisory: in the D12/D11 probe **28 of the 44 advertised
playlists near the two centres were dead** (`404 Not Found` from Wowza) or had no stream
URL, and a few cameras changed liveness between probe rounds. Only playlists that returned
a real `ffprobe` stream were kept. Every Caltrans camera stores its probe result in
`source.probe` plus the 5 s static JPEG fallback URL.

### Caltrans D12 — Orange County / Santa Ana (7 live)

| id | camera | resolution | fps | distance to centre |
|---|---|---|---|---|
| `ca-423` | I-5 NB just south of SR-57/SR-22 | 1280×720 | 30 | 109 m |
| `ca-110` | I-5 Orangewood Avenue | 1280×720 | 30 | 704 m |
| `ca-441` | SR-57 Chapman | 1280×720 | 25 | 1,032 m |
| `ca-174` | SR-57 Orangewood Avenue Onramp | 1280×720 | 30 | 1,252 m |
| `ca-33` | SR-22 City Drive | 768×432 | 25 | 1,293 m |
| `ca-3` | SR-57 at SR-22 | 1280×720 | 30 | 1,316 m |
| `ca-393` | I-5 Katella & Anaheim Way | 1280×720 | 25 | 1,689 m |

### Caltrans D11 — San Diego / Otay Mesa (9 live)

| id | camera | resolution | fps | distance to centre |
|---|---|---|---|---|
| `sd-159` | I-905 Sanyo Avenue 1 | 1280×1024 | 30 | 428 m |
| `sd-160` | I-905 Sanyo Avenue 2 | 1280×1024 | 30 | 428 m |
| `sd-552` | SR-125 southbound at SR-11 | 640×480 | 20 | 611 m |
| `sd-100` | I-905 Siempre Viva (bottom) | 640×480 | 20 | 726 m |
| `sd-250` | I-905 Siempre Viva (B) | 640×480 | 20 | 726 m |
| `sd-550` | SR-125 northbound at Otay Mesa Rd. | 640×480 | 20 | 836 m |
| `sd-549` | SR-125 southbound at Otay Mesa Rd. | 640×480 | 20 | 943 m |
| `sd-167` | I-905 at SR-11 Enrico Fermi 1 | 1280×1024 | 30 | 1,571 m |
| `sd-168` | I-905 at SR-11 Enrico Fermi 2 | 1280×1024 | 30 | 1,573 m |

The paired cameras (`159/160`, `100/250`, `167/168`) are two physical streams aimed at
the same interchange; they stay listed separately because they are independent feeds.

## Accepted: 1 fps JPEG radar

| Cluster | Cameras | Source | Probe result | Geometry |
|---|---|---|---|---|
| `times_square` (DOT) | 14 | `webcams.nyctmc.org` keyless JPEG | 352×240, ~1 fps, hash changes | hand-calibrated heading, `pose-derived`, `verified: false` |

## Rejected sources (probed, exact reason)

| Source | Probe | Why it was rejected |
|---|---|---|
| **TfL JamCams** | `api.tfl.gov.uk/Place/Type/JamCam` → 200, 889 places | `.mp4` is an 11.3 s clip regenerated every 5–7 min, 352×288. Not live video. |
| **Singapore LTA / data.gov.sg** | `api.data.gov.sg/v1/transport/traffic-images` → 200 | Only 8 cameras left; same image bytes for minutes. |
| **Windy Webcams** | `api.windy.com/webcams/api/v3/webcams` → 403 | Requires `x-windy-api-key`; free tier is embed-only, no continuous stream. |
| **Oregon TripCheck** | `tripcheck.com/Scripts/roads/*.js` → 404; `/RoadCams/` → 403 | WAF blocks the VPS; no keyless JSON inventory. |
| **WSDOT Seattle** | `wsdot.wa.gov/Traffic/api/.../GetHighwayCamerasAsJson` → 404 | Access code required; keyless path removed. |
| **FDOT / 511FL** | `fl511.com/api/cameras` → 404 JSON; `api.fl511.com` → TLS handshake failure | No keyless camera endpoint. |
| **TxDOT DriveTexas** | `drivetexas.org` → connection reset by peer | WAF drops the VPS; no keyless API. |
| **MassDOT** | `mass511.com/api/cameras` → 200 HTML | SPA shell, not JSON; needs a key/portal token. |
| **UK National Highways** | `trafficengland.com/api/cameras` and `/api/webcams` → 404 HTML | No keyless public camera API. |
| **Hong Kong TD** | `tdcctv.data.one.gov.hk/` → 403 redirect; guessed JPEG paths → 404 | No discoverable keyless inventory from the VPS. |
| **Taiwan MOTC (TDX)** | `tdx.transportdata.tw/.../City/Taipei` → 200 JSON with lat/lon and player URLs | Real metadata, but `hls.bote.gov.taipei` timed out from the VPS, so no stream could be verified. |
| **DriveBC (British Columbia)** | `www.drivebc.ca/api/webcams` → 200, 1,073 cameras with lat/lon/orientation | `update_period_mean` ≈ 853 s (14 min) and JPEG only. Too stale to badge LIVE. |
| **Finland Digitraffic** | `tie.digitraffic.fi/api/weathercam/v1/stations` → 200, 806 stations with lat/lon | JPEG stills refresh every ~5 min (verified unchanged over 60 s). Good open data, wrong cadence. |
| **Germany Autobahn** | `verkehr.autobahn.de/o/autobahn/A1|A3|A9/services/webcam` → 200 `{"webcam":[]}` | No cameras published for the probed roads. |
| **NSW Live Traffic** | `livetraffic.com/api/cameras` → 404 `NO_MATCHING_ACTION` | Unknown action; no keyless documented endpoint. |
| **NZTA Journeys** | `journeys.nzta.govt.nz/api/cameras` → 400 “API only accepts JSON requests” | Endpoint rejects the documented GET shape; no keyless stream found. |
| **Iceland Road Administration** | `road.is/api/*` → 200 HTML | Next.js SPA; no keyless camera API found. |
| **Caltrans D01–D09** | `cwwp2.dot.ca.gov/data/d01..d09/...` → HTTP 500 | District JSON layer broken at probe time. |

## Verification commands

```bash
# Caltrans inventory + ffprobe each playlist near a centre
.venv/bin/python -m ingest.caltrans --district d12 --lat 33.7909 --lon -117.8904 --radius 1800

# Pull one 5 s segment and write eight real frames
.venv/bin/python -m ingest.capture_samples --cluster caltrans_d12_santa_ana --live-only

# Registry integrity (no unverified/private hosts, honest geometry flags)
.venv/bin/pytest tests/test_feed_registry.py tests/test_caltrans.py
```

## Honesty notes

- Every camera keeps `calibration.status: "pose-derived"` and
  `homography.verified: false`. Only `tools/calibrate_homography.py` may promote one.
- Caltrans `direction` is a coarse compass field on a freeway gantry; it is not a measured
  azimuth. The FOV cone is therefore approximate.
- A camera's `feed_verified_live` flag means the operator feed was probed live. The UI
  `LIVE` badge is stricter: it only appears when this server currently holds a live frame
  from the live overlay.
- No video, playlist segment or stream is committed. Samples are small JPEGs only.
