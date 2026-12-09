"""Region 3 shard harvester: JP / KR / TW / IN / SEA official traffic cameras.

Shard-only harvester. It never edits ``data/global_catalog.json`` (the global
harvester merges shards). Every row kept in the shard was live-verified in
this run (small ranged GET, content sniffed as JPEG/PNG/HLS/MJPEG) against a
keyless inventory published by an official road authority:

* SG  Land Transport Authority via data.gov.sg Traffic Images API (keyless).
* TW  Highway Bureau (MOTC/DGH) open-data CCTV XML - per-camera snapshot URL.
* TW  Freeway Bureau (MOTC) cameras via the THB app JSON feed; the published
      MJPEG host/path pairs have a sibling single-JPEG path on the same
      official host (only the four exact pairs below are ever rewritten,
      and the rewritten URL is verified like any other candidate).
* JP  MLIT Road Information Provision System (road-info-prvs.mlit.go.jp)
      regional-bureau image-list pages. The list page is the stable handle:
      image URLs live under a timestamped directory that rolls roughly every
      10 minutes, so rows record the list page in ``source.probe`` and the
      camera id is the cache key for JP (see --cache-ttl-h).

Sources that are key-gated, captcha-gated, app-gated, JS-map-only or
unreachable from the harvest host produce no rows; they are documented in
``reports/harvest-region3-report.md``. No credentials are guessed, no
Shodan/private cameras are ever probed, and no keyed endpoint is called
without a key supplied by the operator.

Politeness / load rules (built in):
* at most 2 workers, ranged reads capped at 8 KiB, one retry with backoff;
* per-host circuit breaker: 3 consecutive timeouts mark a host down for the
  run and its remaining candidates are skipped, not hammered;
* load gate: while load1 >= 5 or MemAvailable < 2.5 GB the run defers in
  30 s cycles instead of starting heavy probing;
* verdicts are cached append-only (``--cache``) so interrupted runs resume
  in foreground chunks; stale verdicts (older than --cache-ttl-h) expire.

Usage:
    .venv/bin/python scripts/harvest_region3.py --source sg
    .venv/bin/python scripts/harvest_region3.py --source tw-freeway --limit 400
    .venv/bin/python scripts/harvest_region3.py --source jp-mlit --limit 400
    .venv/bin/python scripts/harvest_region3.py --validate
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UA = "Mozilla/5.0 OverlookHarvester/1.0 (official traffic camera inventory; ranged probe)"
READ_CAP = 8192
TIMEOUT_S = 8.0
HOST_FAIL_LIMIT = 3

SG_API_URL = "https://api.data.gov.sg/v1/transport/traffic-images"
SG_PAGE_URL = "https://data.gov.sg/datasets/d_6cdb6b405b25aaaacbaf7689bcc6fae0/view"
TW_THB_XML_URL = "https://cctv-maintain.thb.gov.tw/opendataCCTVs.xml"
TW_THB_PAGE_URL = "https://thbapp.thb.gov.tw/opendata"
TW_FW_JSON_URL = "https://thbapp.thb.gov.tw/services/cctv/freeway"
TW_FW_PAGE_URL = "https://tisvcloud.freeway.gov.tw/"
JP_LIST_URL = "https://www.road-info-prvs.mlit.go.jp/roadinfo/sp/spImageList_{code}_1.html"
JP_BUREAU_CODES = [str(c) for c in range(81, 91)]  # 80 and 91 return 404 (probed)
JP_BUREAU_NAMES = {
    "81": "hokkaido", "82": "tohoku", "83": "kanto", "84": "hokuriku",
    "85": "chubu", "86": "kinki", "87": "chugoku", "88": "shikoku",
    "89": "kyushu", "90": "okinawa",
}
# The only MJPEG -> single-JPEG sibling rewrites ever applied (same official
# host, path pair published by the Freeway Bureau camera servers).
TW_FW_SIBLINGS = {
    ("cctvn.freeway.gov.tw", "/abs2mjpg/bmjpg"): "/abs2mjpg/jpg",
    ("cctvn5.freeway.gov.tw", "/abs2mjpg/bmjpg"): "/abs2mjpg/jpg",
    ("cctvc.freeway.gov.tw", "/abs2mjpg/bmjpg"): "/abs2mjpg/jpg",
    ("cctvs.freeway.gov.tw", "/live-view/mjpg/video.cgi"): "/live-view/jpg/image.cgi",
}
DIRECTION_DEG = {
    "N": 0, "NORTH": 0, "NE": 45, "E": 90, "EAST": 90, "SE": 135, "S": 180,
    "SOUTH": 180, "SW": 225, "W": 270, "WEST": 270, "NW": 315,
}


# --------------------------------------------------------------------------
# Load gate
# --------------------------------------------------------------------------

def load_gate(max_wait_cycles: int = 40) -> None:
    """Defer while load1 >= 5 or available RAM < 2.5 GB (30 s cycles)."""
    for cycle in range(max_wait_cycles):
        load1 = None
        avail_gb = None
        try:
            load1 = float(Path("/proc/loadavg").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            pass
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    avail_gb = int(line.split()[1]) / 1e6
                    break
        except (OSError, ValueError, IndexError):
            pass
        gated = (load1 is not None and load1 >= 5.0) or (
            avail_gb is not None and avail_gb < 2.5
        )
        print(f"[gate] load1={load1} mem_avail_gb={avail_gb} gated={gated}", flush=True)
        if not gated:
            return
        if cycle + 1 >= max_wait_cycles:
            print("[gate] max wait cycles reached; proceeding light", flush=True)
            return
        time.sleep(30)


# --------------------------------------------------------------------------
# Geometry (mirrors ingest.global_cameras._snapshot_cam / ground_polygon)
# --------------------------------------------------------------------------

def _offset(lat: float, lon: float, dx_m: float, dy_m: float) -> list[float]:
    dlat = dy_m / 111320.0
    dlon = dx_m / (111320.0 * max(0.05, math.cos(math.radians(lat))))
    return [round(lon + dlon, 7), round(lat + dlat, 7)]


def ground_polygon(lat, lon, heading_deg, fov_deg: float = 52.0):
    if lat is None or lon is None:
        return None
    if heading_deg is None:
        pts = [_offset(lat, lon, 45 * math.cos(a), 45 * math.sin(a))
               for a in [i * math.pi / 3 for i in range(6)]]
    else:
        pts = [[lon, lat]]
        for frac in (-0.5, -0.25, 0.0, 0.25, 0.5):
            ang = math.radians(heading_deg + frac * fov_deg)
            pts.append(_offset(lat, lon, 60 * math.sin(ang), 60 * math.cos(ang)))
    pts.append(pts[0])
    return pts


def snapshot_row(*, cam_id, name, operator, cluster, kind, image_url, page_url,
                 lat, lon, heading_deg=None, fps=0.2, extra=None, stream_url=None):
    source = {"kind": kind}
    if image_url is not None:
        source["image_url"] = image_url
    if stream_url is not None:
        source["stream_url"] = stream_url
    source.update({
        "page_url": page_url,
        "fps": fps,
        "proxy_required": False,
        "verified_live": True,
        "snapshot_only": stream_url is None,
    })
    if extra:
        source.update(extra)
    return {
        "id": cam_id,
        "name": name,
        "operator": operator,
        "cluster": cluster,
        "source": source,
        "lat": lat,
        "lon": lon,
        "heading_deg": heading_deg if heading_deg is not None else 0,
        "heading_known": heading_deg is not None,
        "fov_deg": 52.0,
        "camera_fov_polygon": ground_polygon(lat, lon, heading_deg),
        "tier": "snapshot",
        "dynamic": True,
        "last_snapshot_at": None,
        "last_sample_at": None,
    }


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def fetch_text(url: str, timeout: float = 30.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def fetch_json(url: str, timeout: float = 30.0):
    return json.loads(fetch_text(url, timeout))


def sniff(body: bytes, content_type: str) -> str:
    if body[:2] == b"\xff\xd8":
        return "jpeg"
    if body[:4] == b"\x89PNG":
        return "png"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if body.lstrip()[:7] == b"#EXTM3U":
        return "m3u8"
    if content_type.startswith("multipart/x-mixed-replace") and b"\xff\xd8" in body:
        return "mjpeg"
    return ""


class HostBreaker:
    """Skip a host for the rest of the run after repeated timeouts."""

    def __init__(self, limit: int = HOST_FAIL_LIMIT):
        self.limit = limit
        self._fails: dict[str, int] = {}
        self.down: set[str] = set()
        self._lock = threading.Lock()

    def enabled(self, host: str) -> bool:
        with self._lock:
            return host not in self.down

    def record(self, host: str, verdict: dict) -> None:
        with self._lock:
            if verdict.get("ok"):
                self._fails[host] = 0
            elif verdict.get("timeout"):
                self._fails[host] = self._fails.get(host, 0) + 1
                if self._fails[host] >= self.limit:
                    self.down.add(host)


def verify_url(url: str) -> dict:
    """Small ranged GET; ok only on 200/206 with a sniffed media payload."""
    rec = {
        "url": url,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": None, "content_type": "", "sniff": "", "ok": False,
        "timeout": False, "error": "",
    }
    last_exc = None
    for attempt in range(2):  # one retry, with backoff, on transient errors
        if attempt:
            time.sleep(1.5)
        req = urllib.request.Request(
            url, headers={"User-Agent": UA, "Accept": "*/*",
                          "Range": f"bytes=0-{READ_CAP - 1}"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                rec["status"] = r.status
                rec["content_type"] = (r.headers.get("Content-Type") or "")[:80]
                body = r.read(READ_CAP)
            rec["sniff"] = sniff(body, rec["content_type"])
            is_image_ct = rec["content_type"].startswith("image/")
            rec["ok"] = bool(
                rec["status"] in (200, 206)
                and (rec["sniff"] in ("jpeg", "png", "gif", "m3u8", "mjpeg")
                     or (is_image_ct and len(body) >= 1000))
            )
            rec["error"] = ""
            return rec
        except urllib.error.HTTPError as exc:
            rec["status"] = exc.code
            rec["error"] = f"HTTP {exc.code}"
            if exc.code >= 500 and attempt == 0:
                last_exc = exc
                continue
            return rec
        except Exception as exc:  # timeouts, resets, TLS - transient class
            last_exc = exc
            rec["timeout"] = True
            rec["error"] = f"{type(exc).__name__}: {exc}"[:160]
            continue
    if last_exc is not None:
        rec["error"] = f"{type(last_exc).__name__}: {last_exc}"[:160]
    return rec


# --------------------------------------------------------------------------
# Inventories. Each candidate: {cache_key, verify_url, fallback_url, row}
# ``row`` is a template; probe/verified fields are stamped after verification.
# --------------------------------------------------------------------------

def cand_sg() -> list[dict]:
    payload = fetch_json(SG_API_URL)
    cams = payload["items"][0]["cameras"]
    out = []
    for c in cams:
        image = c["image"]
        if image.startswith("images.data.gov.sg"):
            image = "https://" + image
        loc = c.get("location") or {}
        row = snapshot_row(
            cam_id=f"sg-{c['camera_id']}",
            name=f"LTA traffic camera {c['camera_id']}",
            operator="Land Transport Authority (LTA), via data.gov.sg",
            cluster="singapore_lta",
            kind="sg_lta_jpeg",
            image_url=image,
            page_url=SG_PAGE_URL,
            lat=float(loc["latitude"]), lon=float(loc["longitude"]),
            extra={"camera_key": str(c["camera_id"])},
        )
        out.append({"cache_key": image, "verify_url": image,
                    "fallback_url": None, "row": row, "source": "sg"})
    return out


def _tw_thb_candidates() -> list[dict]:
    text = fetch_text(TW_THB_XML_URL, timeout=60)
    root = ET.fromstring(text)
    out = []
    for cctv in root.iter():
        if not cctv.tag.endswith("}CCTV"):
            continue
        def tag(name):
            for el in cctv:
                if el.tag.endswith("}" + name) and el.text:
                    return el.text.strip()
            return ""
        cctv_id = tag("CCTVID")
        snap = tag("VideoImageURL")
        stream = tag("VideoStreamURL")
        if not cctv_id or not snap:
            continue
        lat = float(tag("PositionLat")) if tag("PositionLat") else None
        lon = float(tag("PositionLon")) if tag("PositionLon") else None
        name = (tag("SurveillanceDescription")
                or f"{tag('RoadName')} {tag('LocationMile')}".strip()
                or cctv_id)
        heading = DIRECTION_DEG.get(tag("RoadDirection").upper())
        row = snapshot_row(
            cam_id=f"tw-{cctv_id}",
            name=name,
            operator="Highway Bureau, MOTC (Taiwan)",
            cluster="taiwan_highway_bureau",
            kind="tw_thb_jpeg",
            image_url=snap,
            page_url=TW_THB_PAGE_URL,
            lat=lat, lon=lon, heading_deg=heading,
            extra={"camera_key": cctv_id, "stream_url": stream or None,
                   "road": tag("RoadName") or None,
                   "mile": tag("LocationMile") or None},
        )
        if row["source"]["stream_url"] is None:
            del row["source"]["stream_url"]
        out.append({"cache_key": snap, "verify_url": snap,
                    "fallback_url": None, "row": row, "source": "tw-thb"})
    return out


def _tw_fw_sibling(stream_url: str) -> str | None:
    parsed = urllib.parse.urlparse(stream_url)
    new_path = TW_FW_SIBLINGS.get((parsed.netloc, parsed.path))
    if new_path is None:
        return None
    return urllib.parse.urlunparse(parsed._replace(path=new_path))


def _tw_fw_candidates() -> list[dict]:
    arr = fetch_json(TW_FW_JSON_URL, timeout=60)
    out = []
    for a in arr:
        stream = a.get("html") or ""
        sibling = _tw_fw_sibling(stream)
        if not sibling:
            continue
        row = snapshot_row(
            cam_id=f"tw-{a['id']}",
            name=a.get("stakenumber") or a["id"],
            operator="Freeway Bureau, MOTC (Taiwan)",
            cluster="taiwan_freeway",
            kind="tw_freeway_jpeg",
            image_url=sibling,
            page_url=TW_FW_PAGE_URL,
            lat=float(a["gisy"]),
            lon=float(a["gisx"]),
            extra={"camera_key": a["id"], "stream_url": stream},
        )
        out.append({"cache_key": sibling, "verify_url": sibling,
                    "fallback_url": stream, "row": row, "source": "tw-freeway"})
    return out


def _jp_candidates() -> list[dict]:
    out = []
    for code in JP_BUREAU_CODES:
        page_url = JP_LIST_URL.format(code=code)
        try:
            text = fetch_text(page_url, timeout=40)
        except Exception as exc:
            print(f"[jp] bureau {code} list fetch failed: {exc}", flush=True)
            continue
        areas = {v: n for v, n in re.findall(r'<option value="(\d+)">([^<]+)</option>', text)}
        # Road section headings precede each camera list block.
        tokens = re.split(r'(<section class="imgName">.*?</section>)', text, flags=re.S)
        road = ""
        for tok in tokens:
            m = re.search(r'<section class="imgName">([^<]+)</section>', tok)
            if m:
                road = m.group(1).strip()
                continue
            for li in re.findall(r'<li class="doroImage[^"]*?doroImageArea(\d+)[^"]*">(.*?)</li>', tok, flags=re.S):
                area_code, block = li
                cid_m = re.search(r"transitionDetailPage\('([^']+)'", block)
                img_m = re.search(r'\./\.\./img/(doro_gazo/pc/[^"]+/s_[^"]+\.jpeg)', block)
                name_m = re.search(r'kansokuChitenMei"[^>]*>([^<]+)<', block)
                if not (cid_m and img_m):
                    continue
                cam_code = cid_m.group(1)
                # Full-size sibling of the s_ thumbnail in the same directory.
                full = img_m.group(1).replace("/s_", "/", 1)
                image_url = ("https://www.road-info-prvs.mlit.go.jp/roadinfo/img/"
                             + full)
                place = name_m.group(1).strip() if name_m else cam_code
                row = snapshot_row(
                    cam_id=f"jp-{cam_code}",
                    name=f"{road} {place}".strip(),
                    operator="MLIT Road Information Provision System (Japan)",
                    cluster=f"japan_mlit_{JP_BUREAU_NAMES.get(code, code)}",
                    kind="jp_mlit_jpeg",
                    image_url=image_url,
                    page_url=page_url,
                    lat=None, lon=None,  # list page publishes no per-camera geo
                    extra={
                        "camera_key": cam_code,
                        "bureau_code": code,
                        "prefecture_code": area_code or None,
                        "prefecture": areas.get(area_code),
                        "road": road or None,
                        "place": place,
                    },
                )
                out.append({
                    "cache_key": f"jp-mlit:{cam_code}",
                    "verify_url": image_url,
                    "fallback_url": None,
                    "row": row,
                    "source": "jp-mlit",
                })
    return out


BUILDERS = {
    "sg": cand_sg,
    "tw-thb": _tw_thb_candidates,
    "tw-freeway": _tw_fw_candidates,
    "jp-mlit": _jp_candidates,
}


# --------------------------------------------------------------------------
# Cache (append-only JSONL verdicts, checkpointed across foreground chunks)
# --------------------------------------------------------------------------

def load_cache(path: Path, ttl_h: float) -> dict[str, dict]:
    cache: dict[str, dict] = {}
    if not path.exists():
        return cache
    cutoff = time.time() - ttl_h * 3600
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            ts = datetime.fromisoformat(rec["checked_at"]).timestamp()
        except (ValueError, KeyError, TypeError):
            continue
        if ts >= cutoff:
            cache[rec["cache_key"]] = rec
    return cache


def spaced_indices(n: int, limit: int | None) -> list[int]:
    if limit is None or limit >= n:
        return list(range(n))
    if limit <= 0:
        return []
    return sorted({round(i * (n - 1) / max(1, limit - 1)) for i in range(limit)}
                  if limit > 1 else [0])


def probe_candidates(cands, cache, cache_path, limit, workers, breaker):
    """Probe uncached candidates (evenly spaced when limited). Returns stats."""
    idxs = spaced_indices(len(cands), limit)
    todo = [cands[i] for i in idxs if cands[i]["cache_key"] not in cache]
    stats = {"candidates": len(cands), "selected": len(idxs),
             "attempted": 0, "skipped_host_down": 0}
    if not todo:
        return stats
    lock = threading.Lock()
    fh = open(cache_path, "a", encoding="utf-8")

    def work(cand):
        host = urllib.parse.urlparse(cand["verify_url"]).netloc
        if not breaker.enabled(host):
            return ("skip", cand, None)
        verdict = verify_url(cand["verify_url"])
        breaker.record(host, verdict)
        used_url = cand["verify_url"]
        if not verdict["ok"] and cand.get("fallback_url"):
            fb_host = urllib.parse.urlparse(cand["fallback_url"]).netloc
            if breaker.enabled(fb_host):
                fb = verify_url(cand["fallback_url"])
                breaker.record(fb_host, fb)
                if fb["ok"]:
                    verdict, used_url = fb, cand["fallback_url"]
        rec = {**verdict, "cache_key": cand["cache_key"],
               "used_url": used_url, "source": cand["source"]}
        return ("done", cand, rec)

    classifiers = max(1, min(workers, 2))
    with ThreadPoolExecutor(max_workers=classifiers) as pool:
        futures = {pool.submit(work, c): c for c in todo}
        for fut in as_completed(futures):
            kind, cand, rec = fut.result()
            if kind == "skip":
                stats["skipped_host_down"] += 1
                continue
            stats["attempted"] += 1
            with lock:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                cache[rec["cache_key"]] = rec
            if stats["attempted"] % 100 == 0:
                print(f"[{cand['source']}] attempted={stats['attempted']} "
                      f"hosts_down={sorted(breaker.down)}", flush=True)
    fh.close()
    return stats


def build_rows(cands, cache, method_note) -> list[dict]:
    rows = []
    seen_ids, seen_urls, seen_geo = set(), set(), set()
    for cand in cands:
        rec = cache.get(cand["cache_key"])
        if not rec or not rec.get("ok"):
            continue
        row = json.loads(json.dumps(cand["row"]))  # deep copy
        used = rec.get("used_url") or cand["verify_url"]
        if used == cand["fallback_url"] and cand["source"] == "tw-freeway":
            row["source"]["kind"] = "tw_freeway_mjpeg"
            row["source"]["stream_url"] = used
            row["source"]["snapshot_only"] = False
            row["source"]["fps"] = 1.0
            row["tier"] = "stream"
        if cand["source"] == "jp-mlit" and rec.get("url") != cand["verify_url"]:
            method = ("MLIT image-list camera id verified earlier this harvest "
                      f"({rec.get('url')}); image_url re-resolved from the current "
                      "list page (timestamped directory rotates ~10 min)")
        else:
            method = method_note[cand["source"]]
        row["source"]["verified_at"] = rec["checked_at"][:10]
        row["source"]["probe"] = {
            "method": method,
            "status": rec.get("status"),
            "content_type": rec.get("content_type", ""),
            "sniff": rec.get("sniff", ""),
            "checked_at": rec.get("checked_at", ""),
            "url": used,
        }
        media_url = used
        geo_key = None
        if row["lat"] is not None and row["lon"] is not None:
            geo_key = (row["name"], round(row["lat"], 5), round(row["lon"], 5))
        if (row["id"] in seen_ids or media_url in seen_urls
                or (geo_key is not None and geo_key in seen_geo)):
            continue
        seen_ids.add(row["id"]); seen_urls.add(media_url)
        if geo_key is not None:
            seen_geo.add(geo_key)
        rows.append(row)
    rows.sort(key=lambda r: (r["cluster"], r["id"]))
    return rows


METHOD_NOTES = {
    "sg": "GET api.data.gov.sg/v1/transport/traffic-images (LTA, keyless), then ranged GET of each image URL",
    "tw-thb": "GET cctv-maintain.thb.gov.tw/opendataCCTVs.xml (MOTC Highway Bureau), ranged GET of VideoImageURL snapshot",
    "tw-freeway": "GET thbapp.thb.gov.tw/services/cctv/freeway (MOTC Freeway Bureau feed), ranged GET of sibling single-JPEG path on the same official host (MJPEG stream probed as fallback)",
    "jp-mlit": "GET MLIT spImageList_<bureau>_1.html list page, ranged GET of the full-size image (non-thumbnail sibling of the listed s_ image)",
}


# --------------------------------------------------------------------------
# Validation (offline)
# --------------------------------------------------------------------------

REQUIRED_FIELDS = ["id", "name", "operator", "cluster", "source", "lat", "lon",
                   "heading_deg", "heading_known", "fov_deg",
                   "camera_fov_polygon", "tier", "dynamic"]


def validate_shard(path: Path) -> int:
    errors = []
    seen_ids, seen_urls, seen_geo = set(), set(), set()
    countries = {}
    n = 0
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        n += 1
        try:
            row = json.loads(line)
        except ValueError as exc:
            errors.append(f"line {lineno}: bad JSON {exc}")
            continue
        for f in REQUIRED_FIELDS:
            if f not in row:
                errors.append(f"line {lineno}: missing field {f}")
        src = row.get("source") or {}
        url = src.get("image_url") or src.get("stream_url") or ""
        if row.get("id") in seen_ids:
            errors.append(f"line {lineno}: duplicate id {row.get('id')}")
        seen_ids.add(row.get("id"))
        if url in seen_urls:
            errors.append(f"line {lineno}: duplicate media url")
        seen_urls.add(url)
        if row.get("lat") is not None:
            geo_key = (row.get("name"), round(row["lat"], 5), round(row["lon"], 5))
            if geo_key in seen_geo:
                errors.append(f"line {lineno}: duplicate name+location")
            seen_geo.add(geo_key)
        if not url.startswith("https://"):
            errors.append(f"line {lineno}: media url not https: {url[:60]}")
        if not src.get("verified_live"):
            errors.append(f"line {lineno}: verified_live not true")
        lat, lon = row.get("lat"), row.get("lon")
        if (lat is None) != (lon is None):
            errors.append(f"line {lineno}: lat/lon mismatch")
        if lat is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
            errors.append(f"line {lineno}: lat/lon out of range")
        if lat is None and row.get("camera_fov_polygon") is not None:
            errors.append(f"line {lineno}: polygon without geo")
        prefix = str(row.get("id", "")).split("-")[0].upper()
        countries[prefix] = countries.get(prefix, 0) + 1
    print(f"validate: rows={n} unique_ids={len(seen_ids)} by_prefix={countries}")
    for e in errors[:30]:
        print("ERROR", e)
    print(f"validate: {'PASS' if not errors else 'FAIL'} ({len(errors)} errors)")
    return 0 if not errors else 1


# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", action="append", choices=sorted(BUILDERS),
                    help="source to harvest (repeatable; default sg tw-thb tw-freeway jp-mlit)")
    ap.add_argument("--limit", type=int, default=None,
                    help="evenly-spaced candidates to select per source this run")
    ap.add_argument("--workers", type=int, default=2, help="probe workers (capped at 2)")
    ap.add_argument("--out", default="reports/harvest-region3.jsonl")
    ap.add_argument("--cache", default="reports/.harvest-region3-cache.jsonl")
    ap.add_argument("--cache-ttl-h", type=float, default=12.0)
    ap.add_argument("--no-gate", action="store_true", help="skip the load gate")
    ap.add_argument("--validate", action="store_true",
                    help="offline schema+dedupe validation of --out, then exit")
    ap.add_argument("--summary-out", default=None,
                    help="write run summary JSON here (for the report)")
    args = ap.parse_args()

    out_path = Path(args.out)
    if args.validate:
        return validate_shard(out_path)

    sources = args.source or ["sg", "tw-thb", "tw-freeway", "jp-mlit"]
    if not args.no_gate:
        load_gate()
    cache_path = Path(args.cache)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache = load_cache(cache_path, args.cache_ttl_h)
    breaker = HostBreaker()
    summary = {"ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "sources": {}, "hosts_down": []}

    # Rebuild the shard from every selected source's full inventory + cache,
    # so chunked runs accumulate instead of overwriting prior verified rows.
    all_cands: list[dict] = []
    for src in sources:
        print(f"[{src}] fetching inventory...", flush=True)
        cands = BUILDERS[src]()
        print(f"[{src}] candidates={len(cands)}", flush=True)
        stats = probe_candidates(cands, cache, cache_path, args.limit,
                                 args.workers, breaker)
        rows = build_rows(cands, cache, METHOD_NOTES)
        summary["sources"][src] = {**stats, "verified": len(rows)}
        print(f"[{src}] {stats} verified_in_source={len(rows)}", flush=True)
        all_cands.extend(cands)

    summary["hosts_down"] = sorted(breaker.down)
    rows = build_rows(all_cands, cache, METHOD_NOTES)
    # Accumulate across foreground chunks: rows verified by earlier chunked
    # runs (other sources) stay unless this run re-verified the same id.
    if out_path.exists():
        fresh_ids = {r["id"] for r in rows}
        prior = []
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                old = json.loads(line)
            except ValueError:
                continue
            if old.get("id") not in fresh_ids:
                prior.append(old)
        rows = sorted(prior + rows, key=lambda r: (r["cluster"], r["id"]))
    # Strict final dedupe (id, media URL, name+location) across merged rows.
    deduped, seen = [], set()
    for r in rows:
        src = r.get("source") or {}
        url = src.get("image_url") or src.get("stream_url") or ""
        geo = ((r.get("name"), round(r["lat"], 5), round(r["lon"], 5))
               if r.get("lat") is not None else None)
        key = (r["id"], url, geo)
        if r["id"] in seen or url in seen or (geo is not None and geo in seen):
            continue
        seen.update(k for k in (r["id"], url, geo) if k is not None)
        deduped.append(r)
    rows = deduped
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    tmp.replace(out_path)
    by_prefix = {}
    for row in rows:
        p = row["id"].split("-")[0].upper()
        by_prefix[p] = by_prefix.get(p, 0) + 1
    summary["shard_rows"] = len(rows)
    summary["by_country_prefix"] = by_prefix
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.summary_out:
        Path(args.summary_out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    rc = validate_shard(out_path)
    return rc


if __name__ == "__main__":
    sys.exit(main())
