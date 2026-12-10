"""Region 1 shard harvester: US state DOT / 511 + Canada provincial cameras.

Shard-only harvester for the Overlook global catalogue. It probes official
state/provincial traffic-camera inventories published by US state DOT / 511
agencies and Canadian provincial agencies, live-verifies every candidate
media URL (HTTP 200 + JPEG/PNG/GIF/WebP/HLS sniff on a small read), and
writes verified rows in the exact ``ingest.global_cameras._snapshot_cam``
schema (plus ``source.verified_at`` / ``source.probe``) to
``reports/harvest-region1.jsonl``. The main catalogue file is never edited;
the global harvester owns the merge. Rows duplicate of the existing
catalogue (``data/global_catalog.json`` + ``config/clusters.json``) by media
URL, id or location+name are dropped at merge time and counted.

Keyless official sources only. Developer-API sources that require a key,
WAF-blocked pages and unreachable inventories are reported in the summary
and in ``reports/harvest-region1-report.md``, never padded into the shard.

Politeness: sequential probing (one worker), 8 KB sniff reads, a small
delay between probes, one retry with backoff on transport errors / 429 /
5xx, and a load gate (defers while 1-minute load >= 5 or available RAM
< 2.5 GB). Verification results are cached per source under --cache-dir
(default ``/tmp/opencode/overlook-region1-cache``) so interrupted runs
resume instead of re-probing upstream agencies.

Usage:
    .venv/bin/python scripts/harvest_region1.py                  # all sources + merge
    .venv/bin/python scripts/harvest_region1.py --only colorado  # one source (checkpointed row file)
    .venv/bin/python scripts/harvest_region1.py --merge-only     # merge kept-*.jsonl + validate
    .venv/bin/python scripts/harvest_region1.py --validate       # offline schema + dedupe check
    .venv/bin/python scripts/harvest_region1.py --probe-pages    # probe every agency landing page
    .venv/bin/python scripts/harvest_region1.py --skip-verify    # parser smoke test only
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ingest import caltrans as caltrans_ingest  # noqa: E402
from ingest.global_cameras import _snapshot_cam  # noqa: E402

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
TODAY = datetime.now(timezone.utc).date().isoformat()

COMPASS = {
    "NB": 0, "NORTHBOUND": 0, "SB": 180, "SOUTHBOUND": 180,
    "EB": 90, "EASTBOUND": 90, "WB": 270, "WESTBOUND": 270,
    "N": 0, "NORTH": 0, "NE": 45, "NORTHEAST": 45, "NW": 315, "NORTHWEST": 315,
    "S": 180, "SOUTH": 180, "SE": 135, "SOUTHEAST": 135, "SW": 225, "SOUTHWEST": 225,
    "E": 90, "EAST": 90, "W": 270, "WEST": 270,
    "INBOUND": None, "OUTBOUND": None, "BOTH": None, "NONE": None, "UNKNOWN": None,
}


def heading_from(text) -> int | None:
    if text is None:
        return None
    key = str(text).strip().upper().replace(" ", "").replace("-", "")
    if key in COMPASS:
        return COMPASS[key]
    m = re.search(r"\b(NORTHBOUND|SOUTHBOUND|EASTBOUND|WESTBOUND|NB|SB|EB|WB)\b", str(text).upper())
    return COMPASS.get(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# Load gate: defer heavy steps while the host is busy (1M load >= 5 or
# available RAM < 2.5 GB). Sequential single-worker probing stays tiny.
# ---------------------------------------------------------------------------

def load_gate() -> None:
    while True:
        load1 = 0.0
        avail_mb = 0
        try:
            load1 = float(Path("/proc/loadavg").read_text().split()[0])
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    avail_mb = int(line.split()[1]) // 1024
                    break
        except (OSError, IndexError, ValueError):
            return
        if load1 < 5.0 and avail_mb >= 2560:
            return
        print(f"  [load-gate] load1={load1:.2f} mem_avail={avail_mb}MB -> waiting 30s", flush=True)
        time.sleep(30)


# ---------------------------------------------------------------------------
# HTTP helpers (polite: timeouts, small reads, one retry with backoff)
# ---------------------------------------------------------------------------

def _get_json(url: str, timeout: float = 45.0) -> object:
    with httpx.Client(timeout=timeout, follow_redirects=True,
                      headers={"User-Agent": UA, "Accept": "application/json,application/geo+json,*/*"}) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.json()


def media_url_of(row: dict) -> str | None:
    src = row.get("source") or {}
    return src.get("image_url") or src.get("static_url") or src.get("stream_url")


def sniff(body: bytes) -> str:
    if body[:2] == b"\xff\xd8":
        return "jpeg"
    if body[:4] == b"\x89PNG":
        return "png"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "webp"
    if body.lstrip()[:7] == b"#EXTM3U":
        return "m3u8"
    return ""


def verify_one(client: httpx.Client, url: str, *, retries: int = 1) -> dict:
    rec: dict = {"url": url, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    for attempt in range(retries + 1):
        try:
            with client.stream("GET", url) as r:
                rec["status"] = r.status_code
                rec["content_type"] = (r.headers.get("content-type") or "")[:60]
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) >= 8192:
                        break
                rec["bytes_read"] = len(body)
            rec["sniff"] = sniff(body)
            rec["ok"] = bool(
                rec["status"] == 200
                and (rec["sniff"] in ("jpeg", "png", "gif", "webp", "m3u8")
                     or (rec["content_type"].startswith("image/") and len(body) >= 1000))
            )
            if rec["status"] in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2.0)
                continue
            return rec
        except Exception as exc:  # noqa: BLE001
            rec["ok"] = False
            rec["error"] = f"{type(exc).__name__}: {exc}"[:180]
            if attempt < retries:
                time.sleep(2.0)
                continue
    return rec


class Verifier:
    """Sequential media verifier with a per-source on-disk cache."""

    def __init__(self, cache_dir: Path, delay_s: float = 0.03):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.delay_s = delay_s

    def _load_cache(self, source: str) -> dict:
        path = self.cache_dir / f"verify-{source}.json"
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}

    def _save_cache(self, source: str, cache: dict) -> None:
        path = self.cache_dir / f"verify-{source}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache))
        tmp.replace(path)

    def verify_rows(self, source: str, rows: list[dict], *, skip: bool = False,
                    limit: int | None = None) -> list[dict]:
        cache = self._load_cache(source)
        kept: list[dict] = []
        checked_now = 0
        todo = rows[:limit] if limit else rows
        with httpx.Client(timeout=10.0, follow_redirects=True,
                          headers={"User-Agent": UA, "Accept": "image/jpeg,image/png,image/*,*/*"}) as client:
            for i, row in enumerate(todo):
                url = media_url_of(row)
                if not url:
                    continue
                if skip:
                    rec = {"ok": True, "status": None, "skipped": True}
                elif url in cache:
                    rec = cache[url]
                else:
                    rec = verify_one(client, url)
                    cache[url] = rec
                    checked_now += 1
                    if self.delay_s:
                        time.sleep(self.delay_s)
                    if checked_now % 50 == 0:
                        self._save_cache(source, cache)
                        print(f"  [{source}] probed {i + 1}/{len(todo)} ({checked_now} new)", flush=True)
                if rec.get("ok"):
                    src = row["source"]
                    src["verified_at"] = TODAY
                    src["probe"] = {
                        "method": "skipped" if skip else "range_get_sniff",
                        "status": rec.get("status"),
                        "content_type": rec.get("content_type"),
                        "sniff": rec.get("sniff", ""),
                        "checked_at": rec.get("checked_at", TODAY),
                    }
                    kept.append(row)
        self._save_cache(source, cache)
        print(f"  [{source}] kept {len(kept)}/{len(rows)}", flush=True)
        return kept


def write_jsonl(rows: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    with tmp.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    tmp.replace(out)


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Source builders: metadata only (verification happens later)
# ---------------------------------------------------------------------------

def candidates_caltrans() -> tuple[list[dict], dict]:
    rows: list[dict] = []
    meta: dict = {"districts": {}}
    for dnum in range(1, 13):
        # ingest.caltrans district labels are d1..d9, d10..d12 (not zero-padded).
        district = f"d{dnum}"
        try:
            entries = caltrans_ingest.fetch_district(district, timeout=30.0)
        except Exception as exc:  # noqa: BLE001
            meta["districts"][district] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
            print(f"  [caltrans] {district}: inventory failed ({meta['districts'][district]['error']})", flush=True)
            continue
        meta["districts"][district] = {"advertised": len(entries)}
        for entry in entries:
            cam = caltrans_ingest.normalize(entry, district=district)
            if not cam or not cam["static_url"] or not cam["in_service"]:
                continue
            update_s = cam.get("static_update_s") or 5.0
            rows.append(_snapshot_cam(
                cam_id=f"ca{dnum:02d}-{cam['index']}",
                name=cam["name"],
                operator=f"Caltrans District D{dnum:02d}",
                cluster=f"caltrans_d{dnum:02d}",
                kind="caltrans_jpeg",
                image_url=cam["static_url"],
                page_url=caltrans_ingest.district_json_url(district),
                lat=cam["lat"], lon=cam["lon"],
                heading_deg=heading_from(cam["direction"]),
                fps=1.0 / update_s if update_s else 0.2,
                extra={
                    "district": district,
                    "index": cam["index"],
                    "stream_url": cam["stream_url"],
                    "route": cam["route"],
                    "county": cam["county"],
                    "static_update_s": update_s,
                },
            ))
    return rows, meta


def candidates_drivebc() -> tuple[list[dict], dict]:
    payload = _get_json("https://www.drivebc.ca/api/webcams", timeout=30.0)
    rows: list[dict] = []
    meta = {"advertised": len(payload), "skipped_off_or_stale": 0, "skipped_no_image": 0}
    for cam in payload:
        if str(cam.get("is_on")) != "True" or str(cam.get("marked_stale")) == "True":
            meta["skipped_off_or_stale"] += 1
            continue
        rel = ((cam.get("links") or {}).get("imageDisplay") or "").split("?")[0]
        coords = ((cam.get("location") or {}).get("coordinates") or [])
        if not rel or len(coords) < 2:
            meta["skipped_no_image"] += 1
            continue
        lon, lat = float(coords[0]), float(coords[1])
        period = float(cam.get("update_period_mean") or 600)
        rows.append(_snapshot_cam(
            cam_id=f"bc-{cam['id']}",
            name=str(cam.get("caption") or cam.get("name") or f"DriveBC {cam['id']}").strip(),
            operator="DriveBC (B.C. Ministry of Transportation)",
            cluster="british_columbia",
            kind="drivebc_jpeg",
            image_url=f"https://www.drivebc.ca{rel}",
            page_url="https://www.drivebc.ca/",
            lat=lat, lon=lon,
            heading_deg=heading_from(cam.get("orientation")),
            fps=1.0 / period if period else 0.002,
            extra={
                "region": str(cam.get("region_name") or ""),
                "highway": str(cam.get("highway_display") or cam.get("highway") or ""),
                "update_period_mean_s": period,
            },
        ))
    return rows, meta


def _carsprogram_candidates(api_base: str, *, prefix: str, cluster: str, operator: str,
                            page_url: str, kind: str) -> tuple[list[dict], dict]:
    """511-vendor GeoJSON (``/cameras/map-features``) -> snapshot cameras.

    One row per feature using its first non-broken view. The vendor preview
    snapshot (``videoPreviewUrl``) is the verified image; the HLS playlist
    (``views[].url`` when it ends in ``.m3u8``) is kept as ``stream_url``.
    """
    payload = _get_json(f"{api_base}/cameras/map-features", timeout=60.0)
    feats = payload.get("features") or []
    rows: list[dict] = []
    meta = {"advertised": len(feats), "skipped_broken_or_no_view": 0, "skipped_no_preview": 0}
    for feat in feats:
        props = feat.get("properties") or {}
        coords = ((feat.get("geometry") or {}).get("coordinates") or [])
        views = props.get("views") or []
        view = next((v for v in views if not v.get("broken")), None)
        if view is None or len(coords) < 2:
            meta["skipped_broken_or_no_view"] += 1
            continue
        stream_url = str(view.get("url") or "")
        preview = str(view.get("videoPreviewUrl") or "")
        image_url = preview or ("" if stream_url.endswith(".m3u8") else stream_url)
        if not image_url:
            meta["skipped_no_preview"] += 1
            continue
        lon, lat = float(coords[0]), float(coords[1])
        extra = {
            "source_id": str(props.get("id") or ""),
            "camera_owner": str(props.get("cameraOwner") or ""),
            "route": str(props.get("route") or ""),
            "view_count": len(views),
            "view_type": str(view.get("type") or ""),
        }
        if stream_url.endswith(".m3u8"):
            extra["stream_url"] = stream_url
        rows.append(_snapshot_cam(
            cam_id=f"{prefix}-{props.get('id')}",
            name=str(props.get("name") or view.get("name") or f"{operator} camera {props.get('id')}").strip(),
            operator=operator,
            cluster=cluster,
            kind=kind,
            image_url=image_url,
            page_url=page_url,
            lat=lat, lon=lon,
            heading_deg=heading_from(props.get("name")),
            fps=0.2,
            extra=extra,
        ))
    return rows, meta


def candidates_colorado() -> tuple[list[dict], dict]:
    return _carsprogram_candidates(
        "https://api-511x-co.carsprogram.org",
        prefix="co", cluster="colorado", operator="Colorado DOT (COtrip)",
        page_url="https://511.cotrip.org/", kind="cotrip_snapshot")


def candidates_minnesota() -> tuple[list[dict], dict]:
    return _carsprogram_candidates(
        "https://api-511x-mn.carsprogram.org",
        prefix="mn", cluster="minnesota", operator="Minnesota DOT (511MN)",
        page_url="https://new.511mn.org/", kind="mn511_snapshot")


def candidates_newyork511() -> tuple[list[dict], dict]:
    return _carsprogram_candidates(
        "https://api-511x-nysdot.carsprogram.org",
        prefix="ny511", cluster="new_york_511", operator="NYSDOT (511NY)",
        page_url="https://511ny.org/", kind="ny511_snapshot")


def _arcgis_query_all(base_url: str, *, page_size: int = 1000) -> list[dict]:
    """Paginate an ArcGIS FeatureServer/MapServer layer query (f=json)."""
    feats: list[dict] = []
    offset = 0
    while True:
        sep = "&" if "?" in base_url else "?"
        url = (f"{base_url}{sep}where=1%3D1&outFields=*&f=json&outSR=4326"
               f"&returnGeometry=true&resultRecordCount={page_size}&resultOffset={offset}")
        payload = _get_json(url, timeout=60.0)
        page = payload.get("features") or []
        feats.extend(page)
        if not payload.get("exceededTransferLimit") or not page:
            break
        offset += len(page)
        time.sleep(0.2)
    return feats


def candidates_florida() -> tuple[list[dict], dict]:
    feats = _arcgis_query_all(
        "https://services.arcgis.com/3wFbqsFPLeKqOlIK/arcgis/rest/services/"
        "FL511_Traffic_Cameras/FeatureServer/0/query")
    rows: list[dict] = []
    meta = {"advertised": len(feats), "skipped_no_image": 0}
    for feat in feats:
        a = feat.get("attributes") or {}
        image = str(a.get("IMAGE") or "")
        try:
            lat, lon = float(a["LATITUDE"]), float(a["LONGITUDE"])
        except (KeyError, TypeError, ValueError):
            meta["skipped_no_image"] += 1
            continue
        if not image:
            meta["skipped_no_image"] += 1
            continue
        rows.append(_snapshot_cam(
            # FL511 IDs repeat across views of one camera; OBJECTID_1 is unique.
            cam_id=f"fl-{a.get('ID')}-{a.get('OBJECTID_1')}",
            name=str(a.get("DESCRIPT") or f"FL511 camera {a.get('ID')}").strip(),
            operator="Florida DOT (FL511)",
            cluster="florida",
            kind="fl511_jpeg",
            image_url=image,
            page_url="https://fl511.com/cctv",
            lat=lat, lon=lon,
            heading_deg=heading_from(a.get("DIRECTION")),
            fps=0.1,
            extra={
                "county": str(a.get("COUNTY") or ""),
                "highway": str(a.get("HIGHWAY") or ""),
                "direction": str(a.get("DIRECTION") or ""),
                "arcgis_timestamp": str(a.get("TIMESTAMP") or ""),
            },
        ))
    return rows, meta


def candidates_north_carolina() -> tuple[list[dict], dict]:
    feats = _arcgis_query_all(
        "https://services.arcgis.com/NuWFvHYDMVmmxMeM/ArcGIS/rest/services/"
        "NCDOT_Cameras/FeatureServer/0/query")
    rows: list[dict] = []
    meta = {"advertised": len(feats), "skipped_no_image": 0}
    for feat in feats:
        a = feat.get("attributes") or {}
        image = str(a.get("ImageUrl") or "")
        try:
            lat, lon = float(a["Latitude"]), float(a["Longitude"])
        except (KeyError, TypeError, ValueError):
            meta["skipped_no_image"] += 1
            continue
        if not image:
            meta["skipped_no_image"] += 1
            continue
        rows.append(_snapshot_cam(
            cam_id=f"nc-{a.get('CameraId') or a.get('OBJECTID')}",
            name=str(a.get("LocationName") or a.get("Description") or f"NCDOT camera {a.get('CameraId')}").strip(),
            operator="NCDOT (DriveNC)",
            cluster="north_carolina",
            kind="ncdot_jpeg",
            image_url=image,
            page_url="https://drivenc.gov/",
            lat=lat, lon=lon,
            heading_deg=None,
            fps=0.1,
            extra={
                "county": str(a.get("County") or ""),
                "highway": str(a.get("Highway") or ""),
                "division": str(a.get("Division") or ""),
                "camera_status": str(a.get("CameraStatus") or ""),
                "image_status": str(a.get("ImageStatus") or ""),
            },
        ))
    return rows, meta


def candidates_quebec_count() -> tuple[list[dict], dict]:
    """Quebec MTMD open-data WFS: inventory only.

    The WFS GeoJSON publishes coordinates and an HTML video-window URL per
    camera, but no direct media URL; the video windows answer HTTP 403 to
    this host (Cloudflare). Counted honestly, zero rows emitted.
    """
    url = ("https://ws.mapserver.transports.gouv.qc.ca/swtq?service=wfs&version=2.0.0"
           "&request=getfeature&typename=ms:infos_cameras&outfile=Camera"
           "&srsname=EPSG:4326&outputformat=geojson")
    payload = _get_json(url, timeout=60.0)
    feats = payload.get("features") or []
    meta = {
        "advertised": len(feats),
        "note": "WFS inventory publishes coordinates + HTML video-window URLs only; "
                "video windows returned HTTP 403 (Cloudflare) from this host, so no media could be verified.",
    }
    return [], meta


SOURCES: dict[str, object] = {
    "caltrans": candidates_caltrans,
    "drivebc": candidates_drivebc,
    "colorado": candidates_colorado,
    "minnesota": candidates_minnesota,
    "newyork511": candidates_newyork511,
    "florida": candidates_florida,
    "north_carolina": candidates_north_carolina,
    "quebec": candidates_quebec_count,
}

# ---------------------------------------------------------------------------
# Dedupe + validation
# ---------------------------------------------------------------------------

def _norm_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _loc_key(lat: float, lon: float, name: str) -> tuple:
    return (round(float(lat), 5), round(float(lon), 5), _norm_name(name))


def existing_catalog_keys() -> tuple[set[str], set[str], set[tuple], set[str]]:
    """Media URLs, ids and location keys already in the main catalogue."""
    urls: set[str] = set()
    ids: set[str] = set()
    locs: set[tuple] = set()

    def absorb(cam: dict) -> None:
        if not cam.get("id"):
            return
        ids.add(str(cam["id"]))
        src = cam.get("source") or {}
        for key in ("image_url", "static_url", "stream_url"):
            if src.get(key):
                urls.add(str(src[key]))
        try:
            locs.add(_loc_key(float(cam["lat"]), float(cam["lon"]), str(cam.get("name") or "")))
        except (KeyError, TypeError, ValueError):
            pass

    global_path = ROOT / "data" / "global_catalog.json"
    try:
        for cam in json.loads(global_path.read_text()).get("cameras") or []:
            absorb(cam)
    except (OSError, ValueError):
        pass
    clusters_path = ROOT / "config" / "clusters.json"
    try:
        cfg = json.loads(clusters_path.read_text())
        for cluster in (cfg.get("clusters") or {}).values():
            for cam in cluster.get("cameras") or []:
                absorb(cam)
    except (OSError, ValueError):
        pass
    return urls, ids, locs, set()


def dedupe_shard(rows: list[dict], existing: tuple[set[str], set[str], set[tuple], set[str]]) -> tuple[list[dict], dict]:
    ex_urls, ex_ids, ex_locs, _ = existing
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()
    seen_locs: set[tuple] = set()
    out: list[dict] = []
    dropped = {"url_within": 0, "id_within": 0, "location_within": 0,
               "url_existing": 0, "id_existing": 0, "location_existing": 0}
    for row in rows:
        url = media_url_of(row) or ""
        loc_key = _loc_key(row["lat"], row["lon"], row["name"])
        if row["id"] in ex_ids:
            dropped["id_existing"] += 1
            continue
        if url and url in ex_urls:
            dropped["url_existing"] += 1
            continue
        if loc_key in ex_locs:
            dropped["location_existing"] += 1
            continue
        if row["id"] in seen_ids:
            dropped["id_within"] += 1
            continue
        if url and url in seen_urls:
            dropped["url_within"] += 1
            continue
        if loc_key in seen_locs:
            dropped["location_within"] += 1
            continue
        seen_ids.add(row["id"])
        if url:
            seen_urls.add(url)
        seen_locs.add(loc_key)
        out.append(row)
    return out, dropped


REQUIRED_ROW_KEYS = {"id", "name", "operator", "cluster", "source", "lat", "lon",
                     "heading_deg", "heading_known", "fov_deg", "camera_fov_polygon", "tier", "dynamic"}


def validate_rows(rows: list[dict]) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for idx, row in enumerate(rows):
        where = row.get("id") or f"row#{idx}"
        missing = REQUIRED_ROW_KEYS - set(row.keys())
        if missing:
            errors.append(f"{where}: missing keys {sorted(missing)}")
            continue
        if row["id"] in seen_ids:
            errors.append(f"{where}: duplicate id")
        seen_ids.add(row["id"])
        url = media_url_of(row) or ""
        if url in seen_urls:
            errors.append(f"{where}: duplicate media url")
        seen_urls.add(url)
        src = row.get("source") or {}
        if src.get("verified_live") is not True:
            errors.append(f"{where}: source.verified_live is not True")
        if not src.get("verified_at"):
            errors.append(f"{where}: source.verified_at missing")
        if not (src.get("image_url") or src.get("static_url")):
            errors.append(f"{where}: source has no image/static url")
        try:
            lat, lon = float(row["lat"]), float(row["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                errors.append(f"{where}: lat/lon out of range")
        except (TypeError, ValueError):
            errors.append(f"{where}: non-numeric lat/lon")
        ring = row.get("camera_fov_polygon") or []
        if len(ring) < 5 or ring[0] != ring[-1]:
            errors.append(f"{where}: polygon not a closed ring")
        if not str(row.get("name") or "").strip():
            errors.append(f"{where}: empty name")
    return errors


# ---------------------------------------------------------------------------
# Agency landing-page probes (all 50 US states + DC + Canada prov/terr)
# ---------------------------------------------------------------------------

JURISDICTIONS: list[tuple[str, str, str, str]] = [
    ("AL", "Alabama", "US", "https://www.algotraffic.com/"),
    ("AK", "Alaska", "US", "https://511.alaska.gov/"),
    ("AZ", "Arizona", "US", "https://www.az511.gov/"),
    ("AR", "Arkansas", "US", "https://idrivearkansas.com/"),
    ("CA", "California", "US", "https://dot.ca.gov/"),
    ("CO", "Colorado", "US", "https://cotrip.org/"),
    ("CT", "Connecticut", "US", "https://newengland511.org/"),
    ("DE", "Delaware", "US", "https://deldot.gov/"),
    ("DC", "District of Columbia", "US", "https://ddot.dc.gov/"),
    ("FL", "Florida", "US", "https://fl511.com/"),
    ("GA", "Georgia", "US", "https://511ga.org/"),
    ("HI", "Hawaii", "US", "https://hidot.hawaii.gov/"),
    ("ID", "Idaho", "US", "https://511.idaho.gov/"),
    ("IL", "Illinois", "US", "https://www.gettingaroundillinois.com/"),
    ("IN", "Indiana", "US", "https://trafficwise.in.gov/"),
    ("IA", "Iowa", "US", "https://www.511ia.org/"),
    ("KS", "Kansas", "US", "https://www.kandrive.org/"),
    ("KY", "Kentucky", "US", "https://transportation.ky.gov/"),
    ("LA", "Louisiana", "US", "https://www.511la.org/"),
    ("ME", "Maine", "US", "https://newengland511.org/"),
    ("MD", "Maryland", "US", "https://chart.maryland.gov/"),
    ("MA", "Massachusetts", "US", "https://newengland511.org/"),
    ("MI", "Michigan", "US", "https://www.michigan.gov/mdot"),
    ("MN", "Minnesota", "US", "https://511mn.org/"),
    ("MS", "Mississippi", "US", "https://mdottraffic.com/"),
    ("MO", "Missouri", "US", "https://www.modot.org/"),
    ("MT", "Montana", "US", "https://www.511mt.net/"),
    ("NE", "Nebraska", "US", "https://dot.nebraska.gov/"),
    ("NV", "Nevada", "US", "https://www.nvroads.com/"),
    ("NH", "New Hampshire", "US", "https://newengland511.org/"),
    ("NJ", "New Jersey", "US", "https://www.511nj.org/"),
    ("NM", "New Mexico", "US", "https://www.nmroads.com/"),
    ("NY", "New York", "US", "https://511ny.org/"),
    ("NC", "North Carolina", "US", "https://drivenc.gov/"),
    ("ND", "North Dakota", "US", "https://www.dot.nd.gov/"),
    ("OH", "Ohio", "US", "https://www.ohgo.com/"),
    ("OK", "Oklahoma", "US", "https://okroads.org/"),
    ("OR", "Oregon", "US", "https://www.tripcheck.com/"),
    ("PA", "Pennsylvania", "US", "https://www.511pa.com/"),
    ("RI", "Rhode Island", "US", "https://newengland511.org/"),
    ("SC", "South Carolina", "US", "https://www.511sc.org/"),
    ("SD", "South Dakota", "US", "https://www.sd511.org/"),
    ("TN", "Tennessee", "US", "https://smartway.tn.gov/"),
    ("TX", "Texas", "US", "https://drivetexas.org/"),
    ("UT", "Utah", "US", "https://udottraffic.utah.gov/"),
    ("VT", "Vermont", "US", "https://newengland511.org/"),
    ("VA", "Virginia", "US", "https://511.vdot.virginia.gov/"),
    ("WA", "Washington", "US", "https://www.wsdot.wa.gov/"),
    ("WV", "West Virginia", "US", "https://transportation.wv.gov/"),
    ("WI", "Wisconsin", "US", "https://511wi.gov/"),
    ("WY", "Wyoming", "US", "https://www.wyoroad.info/"),
    ("BC", "British Columbia", "CA", "https://www.drivebc.ca/"),
    ("AB", "Alberta", "CA", "https://511.alberta.ca/"),
    ("SK", "Saskatchewan", "CA", "https://hotline.gov.sk.ca/"),
    ("MB", "Manitoba", "CA", "https://www.manitoba511.ca/"),
    ("ON", "Ontario", "CA", "https://511ontario.ca/"),
    ("QC", "Quebec", "CA", "https://www.quebec511.info/"),
    ("NB", "New Brunswick", "CA", "https://511.gnb.ca/"),
    ("NS", "Nova Scotia", "CA", "https://novascotia.ca/"),
    ("PE", "Prince Edward Island", "CA", "https://www.princeedwardisland.ca/"),
    ("NL", "Newfoundland and Labrador", "CA", "https://nl511.ca/"),
    ("YT", "Yukon", "CA", "https://511yukon.ca/"),
    ("NT", "Northwest Territories", "CA", "https://www.dot.gov.nt.ca/"),
    ("NU", "Nunavut", "CA", "https://www.gov.nu.ca/"),
]


def probe_pages(cache_dir: Path) -> dict:
    results: dict[str, dict] = {}
    with httpx.Client(timeout=15.0, follow_redirects=True,
                      headers={"User-Agent": UA, "Accept": "*/*"}) as client:
        for code, name, country, url in JURISDICTIONS:
            rec: dict = {"name": name, "country": country, "page_url": url,
                         "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            try:
                with client.stream("GET", url) as r:
                    rec["status"] = r.status_code
                    rec["final_url"] = str(r.url)
                    rec["content_type"] = (r.headers.get("content-type") or "")[:60]
                    body = b""
                    for chunk in r.iter_bytes():
                        body += chunk
                        if len(body) >= 4096:
                            break
                    rec["bytes_read"] = len(body)
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"[:180]
            results[code] = rec
            print(f"  [{code}] {rec.get('status', 'ERR')} {rec.get('error', '')} {url}", flush=True)
            time.sleep(0.05)
    out = cache_dir / "pages.json"
    out.write_text(json.dumps(results, indent=1))
    return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def merge_shard(cache_dir: Path, out_path: Path) -> tuple[list[dict], dict]:
    rows: list[dict] = []
    per_source: dict[str, int] = {}
    for source in SOURCES:
        kept_path = cache_dir / f"kept-{source}.jsonl"
        if kept_path.exists():
            kept = read_jsonl(kept_path)
            per_source[source] = len(kept)
            rows.extend(kept)
    deduped, dropped = dedupe_shard(rows, existing_catalog_keys())
    deduped.sort(key=lambda r: (r["cluster"], r["id"]))
    errors = validate_rows(deduped)
    write_jsonl(deduped, out_path)
    summary = {
        "harvested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "shard": str(out_path),
        "total_rows": len(deduped),
        "per_source_kept": per_source,
        "deduped_dropped": dropped,
        "validation_errors": errors[:20],
    }
    (cache_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    print(f"wrote {len(deduped)} rows to {out_path}; dropped {dropped}")
    return deduped, summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Region 1 shard harvester (US DOT/511 + Canada provincial).")
    ap.add_argument("--out", default=str(ROOT / "reports" / "harvest-region1.jsonl"))
    ap.add_argument("--cache-dir", default="/tmp/opencode/overlook-region1-cache")
    ap.add_argument("--delay", type=float, default=0.03, help="polite delay between media probes (s)")
    ap.add_argument("--only", default=None, help="comma-separated source names (default: all)")
    ap.add_argument("--limit", type=int, default=None, help="max candidate rows to probe per source (testing)")
    ap.add_argument("--skip-verify", action="store_true", help="parser smoke test only; do not probe media URLs")
    ap.add_argument("--merge-only", action="store_true", help="merge kept-*.jsonl checkpoint files into the shard")
    ap.add_argument("--probe-pages", action="store_true", help="probe every agency landing page and exit")
    ap.add_argument("--validate", nargs="?", const="validate", default=None,
                    help="offline schema + dedupe validation of a shard JSONL (default: --out)")
    args = ap.parse_args(argv)

    cache_dir = Path(args.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    if args.validate is not None:
        path = Path(args.out) if args.validate == "validate" else Path(args.validate)
        rows = read_jsonl(path)
        errors = validate_rows(rows)
        from collections import Counter
        print(f"{path}: {len(rows)} rows")
        for k, n in sorted(Counter(r["cluster"] for r in rows).items()):
            print(f"  cluster {k}: {n}")
        for k, n in sorted(Counter(r["source"]["kind"] for r in rows).items()):
            print(f"  kind {k}: {n}")
        ex_urls, ex_ids, ex_locs, _ = existing_catalog_keys()
        overlap_url = sum(1 for r in rows if (media_url_of(r) or "") in ex_urls)
        overlap_id = sum(1 for r in rows if r["id"] in ex_ids)
        overlap_loc = sum(1 for r in rows if _loc_key(r["lat"], r["lon"], r["name"]) in ex_locs)
        print(f"  vs existing catalogue: url_overlap={overlap_url} id_overlap={overlap_id} loc_overlap={overlap_loc}")
        if errors:
            print(f"VALIDATION FAILED ({len(errors)} errors):")
            for e in errors[:30]:
                print(f"  - {e}")
            return 1
        print("VALIDATION OK (schema, unique ids/urls, closed polygons, verified flags)")
        return 0

    if args.probe_pages:
        load_gate()
        results = probe_pages(cache_dir)
        ok = sum(1 for r in results.values() if r.get("status") == 200)
        print(f"pages: {ok}/{len(results)} HTTP 200 -> {cache_dir / 'pages.json'}")
        return 0

    if args.merge_only:
        rows, summary = merge_shard(cache_dir, Path(args.out))
        return 1 if summary["validation_errors"] else 0

    names = [s.strip() for s in args.only.split(",")] if args.only else list(SOURCES)
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        ap.error(f"unknown source(s): {unknown} (known: {', '.join(SOURCES)})")

    verifier = Verifier(cache_dir, delay_s=args.delay)
    for name in names:
        load_gate()
        print(f"== {name}: fetching inventory...", flush=True)
        try:
            candidates, meta = SOURCES[name]()  # type: ignore[operator]
        except Exception as exc:  # noqa: BLE001
            print(f"  [{name}] FAILED: {type(exc).__name__}: {exc}", flush=True)
            (cache_dir / f"summary-{name}.json").write_text(
                json.dumps({"error": f"{type(exc).__name__}: {exc}"[:300]}, indent=1))
            continue
        print(f"  [{name}] candidates={len(candidates)} meta={meta}", flush=True)
        load_gate()
        kept = verifier.verify_rows(name, candidates, skip=args.skip_verify, limit=args.limit)
        write_jsonl(kept, cache_dir / f"kept-{name}.jsonl")
        (cache_dir / f"summary-{name}.json").write_text(
            json.dumps({**meta, "candidates": len(candidates), "verified_kept": len(kept)}, indent=1))

    rows, summary = merge_shard(cache_dir, Path(args.out))
    return 1 if summary["validation_errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
