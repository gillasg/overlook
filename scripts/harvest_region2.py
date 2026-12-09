"""Regional harvester 2 (shard only): UK/EU/Nordics + Australia official traffic cameras.

Polite, sequential, checkpointed prober for keyless official inventories only
(national road administrations / state transport agencies). Every candidate
media URL is live-verified with a small GET (status 200 + JPEG/PNG/HLS sniff,
8 KiB read max) before its row is kept. Dead, key-gated and WAF-blocked sources
are reported in the shard report, never padded into the shard.

Rows use the exact camera schema of ``ingest.global_cameras._snapshot_cam``
plus ``source.verified_at`` / ``source.probe`` (same convention as the region-1
harvester in ``tools/harvest_official_cameras.py``). This script writes only
its own shard (``reports/harvest-region2.jsonl``); the global harvester owns
the merge into the main catalogue. Finland (Fintraffic) and NSW (TfNSW) are
already in the main catalogue and are intentionally not re-harvested here.

Usage:
    .venv/bin/python scripts/harvest_region2.py --only fr
    .venv/bin/python scripts/harvest_region2.py --only all
    .venv/bin/python scripts/harvest_region2.py --validate

Verification results are cached per source under --cache-dir (default
/tmp/opencode/region2-cache) so an interrupted run resumes instead of
re-probing upstream. A load gate defers foreground runs while the 1-minute
load average is >= 5 (HTTP I/O only; one worker; generous per-request timeout).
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

from ingest.global_cameras import _DIRECTION_DEG, _snapshot_cam  # noqa: E402

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
TODAY = datetime.now().date().isoformat()

# Per-source extra headers the operator's media host requires (no credentials).
SOURCE_HEADERS: dict[str, dict[str, str]] = {
    # INMOVES serves the RWS snapshot only with the public RWS referer.
    "nl": {"Referer": "https://www.rwsverkeersinfo.nl/"},
}
SOURCE_CLIENT_HEADERS: dict[str, dict[str, str]] = {
    # Statens vegvesen road-weather-and-view API versioning headers (public).
    "no": {
        "Accept": "application/vnd.svv.v1+json; charset=utf-8",
        "X-System-ID": "vvtraf",
    },
}

COMPASS_EXTRA = {
    "NB": 0, "SB": 180, "EB": 90, "WB": 270,
    "NORTHEAST": 45, "NORTHWEST": 315, "SOUTHEAST": 135, "SOUTHWEST": 225,
    "NORTH-EAST": 45, "NORTH-WEST": 315, "SOUTH-EAST": 135, "SOUTH-WEST": 225,
}


def heading_from(text) -> int | None:
    if text is None:
        return None
    key = str(text).strip().upper().replace(" ", "")
    if key in COMPASS_EXTRA:
        return COMPASS_EXTRA[key]
    if key in _DIRECTION_DEG:
        return _DIRECTION_DEG[key]
    return None


def _get_json(url: str, timeout: float = 30.0, headers: dict | None = None):
    h = {"User-Agent": UA, "Accept": "application/json,*/*"}
    if headers:
        h.update(headers)
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=h) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.json()


# ---------------------------------------------------------------------------
# Load gate (80-90% cascade rule): defer while load1m >= 5, max ~10 min.
# ---------------------------------------------------------------------------

def load_gate(max_wait_s: float = 600.0) -> None:
    waited = 0.0
    while True:
        try:
            load1 = float(Path("/proc/loadavg").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return
        if load1 < 5.0:
            if waited:
                print(f"  [load-gate] load1={load1:.2f} after {waited:.0f}s wait; proceeding", flush=True)
            return
        if waited >= max_wait_s:
            print(f"  [load-gate] load1={load1:.2f} still >=5 after {waited:.0f}s; proceeding anyway (HTTP-only, 1 worker)", flush=True)
            return
        print(f"  [load-gate] load1={load1:.2f} >= 5; waiting 30s (waited {waited:.0f}s)", flush=True)
        time.sleep(30.0)
        waited += 30.0


# ---------------------------------------------------------------------------
# Media verification: small GET, 8 KiB sniff, one retry with backoff.
# ---------------------------------------------------------------------------

def verify_one(client: httpx.Client, url: str) -> dict:
    rec = {"url": url, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    last_err = None
    for attempt in (1, 2):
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
            is_jpeg = body[:2] == b"\xff\xd8"
            is_png = body[:4] == b"\x89PNG"
            is_m3u8 = body.lstrip()[:7] == b"#EXTM3U"
            is_image_ct = rec["content_type"].startswith("image/")
            rec["ok"] = bool(
                rec["status"] == 200
                and (is_jpeg or is_png or is_m3u8 or (is_image_ct and len(body) >= 1000))
            )
            rec["sniff"] = "jpeg" if is_jpeg else "png" if is_png else "m3u8" if is_m3u8 else ""
            rec.pop("error", None)
            return rec
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt == 1:
                time.sleep(1.0)
    rec["ok"] = False
    rec["error"] = f"{type(last_err).__name__}: {last_err}"[:180]
    return rec


class Verifier:
    def __init__(self, cache_dir: Path, delay_s: float = 0.05):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.delay_s = delay_s
        self._caches: dict[str, dict] = {}
        self._clients: dict[str, httpx.Client] = {}

    def _cache(self, source: str) -> dict:
        if source not in self._caches:
            path = self.cache_dir / f"verify-{source}.json"
            try:
                self._caches[source] = json.loads(path.read_text())
            except (OSError, ValueError):
                self._caches[source] = {}
        return self._caches[source]

    def _client(self, source: str) -> httpx.Client:
        if source not in self._clients:
            headers = {"User-Agent": UA, "Accept": "image/jpeg,image/*,*/*"}
            headers.update(SOURCE_HEADERS.get(source, {}))
            self._clients[source] = httpx.Client(
                timeout=10.0, follow_redirects=True, headers=headers,
            )
        return self._clients[source]

    def save(self, source: str) -> None:
        path = self.cache_dir / f"verify-{source}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._cache(source)))
        tmp.replace(path)

    def verify_rows(self, source: str, rows: list[dict]) -> list[dict]:
        cache = self._cache(source)
        client = self._client(source)
        kept: list[dict] = []
        checked_now = 0
        for i, row in enumerate(rows):
            url = (row["source"].get("image_url") or "")
            if not url:
                continue
            if url in cache:
                rec = cache[url]
            else:
                rec = verify_one(client, url)
                cache[url] = rec
                checked_now += 1
                if self.delay_s:
                    time.sleep(self.delay_s)
                if checked_now % 50 == 0:
                    self.save(source)
                    print(f"  [{source}] verified {i + 1}/{len(rows)} ({checked_now} new probes)", flush=True)
            if rec.get("ok"):
                src = row["source"]
                src["verified_at"] = TODAY
                src["probe"] = {
                    "method": "range_get_sniff",
                    "status": rec.get("status"),
                    "content_type": rec.get("content_type"),
                    "checked_at": rec.get("checked_at", TODAY),
                }
                kept.append(row)
        self.save(source)
        for c in self._clients.values():
            c.close()
        self._clients.clear()
        print(f"  [{source}] kept {len(kept)}/{len(rows)}", flush=True)
        return kept


# ---------------------------------------------------------------------------
# Source builders (metadata only; verification happens later)
# ---------------------------------------------------------------------------

def candidates_es_dgt() -> tuple[list[dict], dict]:
    """Spain DGT cameras via the official ArcGIS FeatureServer (nap.dgt.es)."""
    base = ("https://services1.arcgis.com/nCKYwcSONQTkPA4K/arcgis/rest/"
            "services/CamarasDGT/FeatureServer/0/query")
    rows: list[dict] = []
    meta: dict = {"advertised": 0}
    offset = 0
    page = 1000
    while True:
        params = {
            "where": "1=1", "outFields": "*", "returnGeometry": "false",
            "orderByFields": "OBJECTID", "resultOffset": str(offset),
            "resultRecordCount": str(page), "f": "json",
        }
        data = _get_json(base + "?" + "&".join(f"{k}={v}" for k, v in params.items()))
        feats = data.get("features") or []
        if not feats:
            break
        meta["advertised"] += len(feats)
        for feat in feats:
            a = feat.get("attributes") or {}
            image = str(a.get("imagen") or "")
            if not image or a.get("latitud") is None or a.get("longitud") is None:
                continue
            name = " ".join(x for x in [
                str(a.get("carretera") or "").strip(),
                f"PK {a.get('pk')}" if a.get("pk") is not None else "",
                str(a.get("NAMEUNIT") or "").strip(),
            ] if x).strip() or f"DGT camera {a.get('id')}"
            rows.append(_snapshot_cam(
                cam_id=f"es-{a.get('id')}",
                name=name,
                operator="DGT (Dirección General de Tráfico)",
                cluster="spain_dgt",
                kind="dgt_jpeg",
                image_url=image,
                page_url="https://www.dgt.es/conoce-el-estado-del-trafico/camaras-de-trafico/",
                lat=float(a["latitud"]), lon=float(a["longitud"]),
                heading_deg=None,
                fps=1.0 / 3600.0,  # operator refreshes each image hourly
                extra={
                    "camera_id": str(a.get("id") or ""),
                    "road": str(a.get("carretera") or ""),
                    "pk": a.get("pk"),
                    "province_code": str(a.get("provincia") or ""),
                    "direction": str(a.get("sentido") or ""),
                    "municipality": str(a.get("NAMEUNIT") or ""),
                },
            ))
        offset += len(feats)
        if len(feats) < page:
            break
        time.sleep(0.2)
    return rows, meta


def candidates_no_vegvesen() -> tuple[list[dict], dict]:
    """Norway Statens vegvesen measurement sites with webcameras (public API
    behind the official Vegvesen trafikk map, layer ctv)."""
    url = "https://road-weather-and-view.atlas.vegvesen.no/weather-information/measurement-sites"
    payload = _get_json(url, timeout=30.0, headers=SOURCE_CLIENT_HEADERS["no"])
    sites = payload.get("measurementSites") or []
    rows: list[dict] = []
    meta = {"advertised_sites": len(sites), "advertised_cameras": 0,
            "skipped_no_still": 0, "skipped_not_ok_status": 0}
    for site in sites:
        coords = (((site.get("location") or {}).get("geometry") or {}).get("coordinates") or [])
        if len(coords) < 2:
            continue
        lon, lat = float(coords[0]), float(coords[1])
        road = str(((site.get("location") or {}).get("road") or {}).get("name") or "")
        county = str(((site.get("location") or {}).get("county") or {}).get("name") or "")
        for cam in site.get("cameras") or []:
            meta["advertised_cameras"] += 1
            still = str(cam.get("stillImageUrl") or "")
            if not still:
                meta["skipped_no_still"] += 1
                continue
            # Operator-declared status wins over a still-served frame: an
            # EXPIRED camera can still serve a frozen last image.
            if str(cam.get("status") or "OK").upper() != "OK":
                meta["skipped_not_ok_status"] += 1
                continue
            orient = str(cam.get("orientationDescription") or "").strip()
            site_name = str(site.get("name") or site.get("id") or "camera").strip()
            name = f"{site_name} — {orient}" if orient else site_name
            rows.append(_snapshot_cam(
                cam_id=f"no-{cam.get('id')}",
                name=name,
                operator="Statens vegvesen",
                cluster="norway_vegvesen",
                kind="vegvesen_jpeg",
                image_url=still,
                page_url="https://www.vegvesen.no/trafikk/hvaskjer?layers=ctv",
                lat=lat, lon=lon,
                heading_deg=heading_from(orient),
                fps=0.2,
                extra={
                    "camera_id": str(cam.get("id") or ""),
                    "site_id": str(site.get("id") or ""),
                    "site_name": site_name,
                    "camera_status": str(cam.get("status") or ""),
                    "last_updated": str(cam.get("lastUpdated") or ""),
                    "video_url": str(cam.get("videoUrl") or ""),
                    "road": road,
                    "county": county,
                },
            ))
    return rows, meta


def candidates_nl_rws() -> tuple[list[dict], dict]:
    """Netherlands Rijkswaterstaat public cameras (RWS Verkeersinfo API)."""
    payload = _get_json("https://api.rwsverkeersinfo.nl/api/cameras/", timeout=30.0)
    rows: list[dict] = []
    meta = {"advertised": len(payload) if isinstance(payload, list) else 0}
    for cam in payload if isinstance(payload, list) else []:
        image = str(cam.get("static_url") or "")
        if not image or cam.get("latitude") is None or cam.get("longitude") is None:
            continue
        road = str(cam.get("road") or "").strip()
        near = str(cam.get("near") or "").strip()
        name = " ".join(x for x in [road, near] if x).strip() or f"RWS camera {cam.get('id')}"
        attribution = re.sub(r"<[^>]+>", " ", str(cam.get("attribution") or "")).strip()
        rows.append(_snapshot_cam(
            cam_id=f"nl-{cam.get('id')}",
            name=name,
            operator="Rijkswaterstaat (RWS Verkeersinfo)",
            cluster="netherlands_rws",
            kind="rws_jpeg",
            image_url=image,
            page_url="https://www.rwsverkeersinfo.nl/cameras",
            lat=float(cam["latitude"]), lon=float(cam["longitude"]),
            heading_deg=None,
            fps=0.5,
            extra={
                "camera_id": str(cam.get("id") or ""),
                "road": road,
                "near": near,
                "location_description": str(cam.get("location_description") or ""),
                "stream_url": str(cam.get("stream_url") or ""),
                "attribution": attribution,
            },
        ))
    return rows, meta


def candidates_qld() -> tuple[list[dict], dict]:
    """Queensland QLDTraffic webcameras GeoJSON (Queensland TMR)."""
    payload = _get_json("https://data.qldtraffic.qld.gov.au/webcameras.geojson", timeout=30.0)
    feats = payload.get("features") or []
    rows: list[dict] = []
    meta = {"advertised": len(feats)}
    for feat in feats:
        props = feat.get("properties") or {}
        coords = ((feat.get("geometry") or {}).get("coordinates") or [])
        image = str(props.get("image_url") or "")
        if not image or len(coords) < 2:
            continue
        lon, lat = float(coords[0]), float(coords[1])
        rows.append(_snapshot_cam(
            cam_id=f"qld-{props.get('id')}",
            name=str(props.get("description") or f"QLDTraffic {props.get('id')}").strip(),
            operator="QLDTraffic (Queensland TMR)",
            cluster="queensland",
            kind="qldtraffic_jpeg",
            image_url=image,
            page_url="https://qldtraffic.qld.gov.au/cameras.html",
            lat=lat, lon=lon,
            heading_deg=heading_from(props.get("direction")),
            fps=0.1,
            extra={
                "district": str(props.get("district") or ""),
                "locality": str(props.get("locality") or ""),
                "postcode": str(props.get("postcode") or ""),
                "api_url": str(props.get("url") or ""),
            },
        ))
    return rows, meta


def candidates_fr_lyon() -> tuple[list[dict], dict]:
    """Métropole de Lyon CRITER webcameras via the official Grand Lyon WFS
    (dataset on data.gouv.fr). France's national DIR/Bison Futé camera layer
    has no statically resolvable keyless inventory (see report)."""
    url = ("https://data.grandlyon.com/geoserver/metropole-de-lyon/ows?"
           "SERVICE=WFS&VERSION=2.0.0&request=GetFeature"
           "&typename=metropole-de-lyon:pvo_patrimoine_voirie.pvocameracriter"
           "&outputFormat=application/json&SRSNAME=EPSG:4326")
    payload = _get_json(url, timeout=30.0)
    feats = payload.get("features") or []
    rows: list[dict] = []
    meta = {"advertised": payload.get("totalFeatures") or len(feats)}
    for feat in feats:
        props = feat.get("properties") or {}
        coords = ((feat.get("geometry") or {}).get("coordinates") or [])
        image = str(props.get("url") or "")
        if not image or len(coords) < 2:
            continue
        lon, lat = float(coords[0]), float(coords[1])
        nom = str(props.get("nom") or "").strip()
        lib = str(props.get("libellelong") or "").strip()
        name = f"{nom} ({lib})" if nom and lib and lib != nom else (nom or lib or f"CRITER {props.get('identifiant')}")
        rows.append(_snapshot_cam(
            cam_id=f"fr-lyon-{props.get('identifiant')}",
            name=name,
            operator="Métropole de Lyon (CRITER)",
            cluster="france_lyon",
            kind="lyon_criter_jpeg",
            image_url=image,
            page_url="https://data.grandlyon.com/",
            lat=lat, lon=lon,
            heading_deg=None,
            fps=1.0 / 60.0,  # dataset: real-time images extracted every minute
            extra={
                "identifiant": str(props.get("identifiant") or ""),
                "maintenance_code": str(props.get("numeromaintenance") or ""),
                "camera_type": str(props.get("typecamera") or ""),
                "provider": str(props.get("fournisseur") or ""),
                "observation": str(props.get("observation") or ""),
            },
        ))
    return rows, meta


def _deep_find(row: dict, keys: tuple[str, ...]) -> object:
    for k in keys:
        if isinstance(row, dict) and row.get(k) not in (None, ""):
            return row[k]
    for v in row.values() if isinstance(row, dict) else []:
        if isinstance(v, dict):
            got = _deep_find(v, keys)
            if got not in (None, ""):
                return got
    return None


def candidates_de_autobahn() -> tuple[list[dict], dict]:
    """Germany Die Autobahn GmbH webcam service (official Autobahn API).
    Defensive parser: the service currently publishes zero webcams, so the
    record shape is matched generically (image URL + coordinates by key)."""
    roads = _get_json("https://verkehr.autobahn.de/o/autobahn", timeout=30.0).get("roads") or []
    rows: list[dict] = []
    meta: dict = {"advertised_roads": len(roads), "advertised_webcams": 0}
    for road in roads:
        try:
            data = _get_json(f"https://verkehr.autobahn.de/o/autobahn/{road}/services/webcam", timeout=30.0)
        except Exception:  # noqa: BLE001 - one bad road must not kill the run
            continue
        for cam in data.get("webcam") or []:
            meta["advertised_webcams"] += 1
            image = _deep_find(cam, ("image_url", "imageUrl", "url", "thumbnail"))
            if isinstance(image, dict):
                image = _deep_find(image, ("url", "href"))
            coords = _deep_find(cam, ("coordinates",))
            lat = cam.get("latitude") if isinstance(cam, dict) else None
            lon = cam.get("longitude") if isinstance(cam, dict) else None
            if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                lon, lat = coords[0], coords[1]
            if not image or lat is None or lon is None:
                continue
            name = str(_deep_find(cam, ("title", "name")) or f"Autobahn webcam {road}").strip()
            rows.append(_snapshot_cam(
                cam_id=f"de-{cam.get('id') or road}",
                name=name,
                operator="Die Autobahn GmbH des Bundes",
                cluster="germany_autobahn",
                kind="autobahn_jpeg",
                image_url=str(image),
                page_url="https://www.autobahn.de/",
                lat=float(lat), lon=float(lon),
                heading_deg=None,
                fps=0.2,
                extra={"road": str(road), "camera_id": str(cam.get("id") or "")},
            ))
        time.sleep(0.05)
    return rows, meta


# ---------------------------------------------------------------------------
# Dedupe + validation + shard merge
# ---------------------------------------------------------------------------

def media_url_of(row: dict) -> str | None:
    return (row.get("source") or {}).get("image_url")


def dedupe(rows: list[dict]) -> tuple[list[dict], dict]:
    seen_urls: set[str] = set()
    seen_loc: set[tuple] = set()
    seen_ids: set[str] = set()
    out: list[dict] = []
    dropped = {"url": 0, "location": 0, "id": 0}
    for row in rows:
        url = media_url_of(row) or ""
        loc_key = (round(float(row["lat"]), 5), round(float(row["lon"]), 5),
                   re.sub(r"[^a-z0-9]+", " ", str(row["name"]).lower()).strip())
        if row["id"] in seen_ids:
            dropped["id"] += 1
            continue
        if url and url in seen_urls:
            dropped["url"] += 1
            continue
        if loc_key in seen_loc:
            dropped["location"] += 1
            continue
        seen_ids.add(row["id"])
        if url:
            seen_urls.add(url)
        seen_loc.add(loc_key)
        out.append(row)
    return out, dropped


REQUIRED_ROW_KEYS = {"id", "name", "operator", "cluster", "source", "lat", "lon",
                     "heading_deg", "heading_known", "fov_deg", "camera_fov_polygon",
                     "tier", "dynamic"}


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
        if not src.get("image_url"):
            errors.append(f"{where}: source has no image url")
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


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_jsonl(rows: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    with tmp.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    tmp.replace(out)


def merge_into_shard(kept: list[dict], clusters: set[str], out: Path) -> tuple[list[dict], dict]:
    existing = [r for r in read_jsonl(out) if r.get("cluster") not in clusters]
    rows, dropped = dedupe(existing + kept)
    rows.sort(key=lambda r: (r["cluster"], r["id"]))
    write_jsonl(rows, out)
    return rows, dropped


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

SOURCES = [
    ("fr", candidates_fr_lyon, {"france_lyon"}),
    ("nl", candidates_nl_rws, {"netherlands_rws"}),
    ("qld", candidates_qld, {"queensland"}),
    ("no", candidates_no_vegvesen, {"norway_vegvesen"}),
    ("es", candidates_es_dgt, {"spain_dgt"}),
    ("de", candidates_de_autobahn, {"germany_autobahn"}),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Regional harvester 2 (UK/EU/Nordics + AU shard, official keyless sources only).")
    ap.add_argument("--out", default=str(ROOT / "reports" / "harvest-region2.jsonl"))
    ap.add_argument("--cache-dir", default="/tmp/opencode/region2-cache")
    ap.add_argument("--delay", type=float, default=0.05, help="polite delay between media probes (s)")
    ap.add_argument("--only", default="all", choices=[s[0] for s in SOURCES] + ["all"],
                    help="run one source chunk (default: all). Shard rows from other sources are preserved.")
    ap.add_argument("--limit", type=int, default=0, help="cap candidates per source (testing only)")
    ap.add_argument("--no-load-gate", action="store_true", help="skip the load1m>=5 deferral gate")
    ap.add_argument("--validate", nargs="?", const="validate", default=None,
                    help="offline schema + dedupe validation of a shard JSONL (default: --out)")
    args = ap.parse_args(argv)
    out = Path(args.out)

    if args.validate is not None:
        path = out if args.validate == "validate" else Path(args.validate)
        rows = read_jsonl(path)
        errors = validate_rows(rows)
        from collections import Counter
        print(f"{path}: {len(rows)} rows")
        for k, n in sorted(Counter(r["cluster"] for r in rows).items()):
            print(f"  cluster {k}: {n}")
        for k, n in sorted(Counter(r["source"]["kind"] for r in rows).items()):
            print(f"  kind {k}: {n}")
        if errors:
            print(f"VALIDATION FAILED ({len(errors)} errors):")
            for e in errors[:30]:
                print(f"  - {e}")
            return 1
        print("VALIDATION OK (schema, unique ids/urls, closed polygons, verified flags)")
        return 0

    if not args.no_load_gate:
        load_gate()

    verifier = Verifier(Path(args.cache_dir), delay_s=args.delay)
    summary: dict = {
        "harvested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "only": args.only, "sources": {},
    }
    selected = SOURCES if args.only == "all" else [s for s in SOURCES if s[0] == args.only]
    for name, builder, clusters in selected:
        print(f"== {name}: fetching inventory…", flush=True)
        try:
            candidates, meta = builder()
        except Exception as exc:  # noqa: BLE001
            summary["sources"][name] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            print(f"  [{name}] FAILED: {summary['sources'][name]['error']}", flush=True)
            continue
        if args.limit:
            candidates = candidates[:args.limit]
        print(f"  [{name}] candidates={len(candidates)} meta={meta}", flush=True)
        kept = verifier.verify_rows(name, candidates)
        rows, dropped = merge_into_shard(kept, clusters, out)
        summary["sources"][name] = {
            **meta, "candidates": len(candidates), "verified": len(kept),
            "shard_total_after": len(rows), "shard_deduped_dropped": dropped,
        }
        print(f"  [{name}] shard now {len(rows)} rows ({out})", flush=True)

    rows = read_jsonl(out)
    errors = validate_rows(rows)
    from collections import Counter
    summary["shard"] = str(out)
    summary["total_rows"] = len(rows)
    summary["by_cluster"] = dict(sorted(Counter(r["cluster"] for r in rows).items()))
    summary["by_kind"] = dict(sorted(Counter(r["source"]["kind"] for r in rows).items()))
    summary["validation_errors"] = errors[:20]
    print(json.dumps(summary, indent=1))
    if errors:
        print(f"WARNING: {len(errors)} validation errors (see summary)")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
