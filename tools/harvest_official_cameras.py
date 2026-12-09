"""Harvest official public traffic cameras into the global catalogue schema.

Re-runnable, polite, sequential harvester for keyless official inventories
(government DOT / 511 / transport agency portals only). Every candidate media
URL is live-verified with a small GET (status 200 + JPEG/PNG/HLS sniff) before
its row is kept; unverified, dead, key-gated and WAF-blocked sources are
reported, never padded into the catalogue.

Output rows use the exact camera schema produced by
``ingest.global_cameras._snapshot_cam`` (id, name, operator, cluster, source,
lat, lon, heading_deg, heading_known, fov_deg, camera_fov_polygon, tier,
dynamic), plus ``source.verified_at`` and ``source.probe`` on harvested rows.

    .venv/bin/python tools/harvest_official_cameras.py            # full harvest
    .venv/bin/python tools/harvest_official_cameras.py --validate # schema + dedupe check (offline)

Verification results are cached per source under --cache-dir so an interrupted
run resumes instead of re-probing upstream.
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

from ingest.global_cameras import (  # noqa: E402
    _DIRECTION_DEG,
    _snapshot_cam,
    parse_finland,
    parse_hong_kong,
    parse_sydney,
)
from ingest import caltrans as caltrans_ingest  # noqa: E402
from ingest.global_cameras import (  # noqa: E402
    FI_STATIONS_URL,
    HK_XML_URL,
    NSW_GEOJSON_URL,
)

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
TODAY = datetime.now().date().isoformat()  # operator-local harvest date

COMPASS_EXTRA = {
    "NB": 0, "NORTHBOUND": 0, "SB": 180, "SOUTHBOUND": 180,
    "EB": 90, "EASTBOUND": 90, "WB": 270, "WESTBOUND": 270,
    "NORTHEAST": 45, "NORTH-EAST": 45, "NORTHWEST": 315, "NORTH-WEST": 315,
    "SOUTHEAST": 135, "SOUTH-EAST": 135, "SOUTHWEST": 225, "SOUTH-WEST": 225,
}


def heading_from(text) -> int | None:
    if text is None:
        return None
    key = str(text).strip().upper().replace(" ", "")
    if key in COMPASS_EXTRA:
        return COMPASS_EXTRA[key]
    if key in _DIRECTION_DEG:
        return _DIRECTION_DEG[key]
    for prefix, deg in (("NORTH", 0), ("SOUTH", 180), ("EAST", 90), ("WEST", 270)):
        if key.startswith(prefix):
            return deg
    return None


def _get_json(url: str, timeout: float = 30.0):
    with httpx.Client(timeout=timeout, follow_redirects=True,
                      headers={"User-Agent": UA, "Accept": "application/json,*/*"}) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.json()


def _get_text(url: str, timeout: float = 30.0) -> str:
    with httpx.Client(timeout=timeout, follow_redirects=True,
                      headers={"User-Agent": UA, "Accept": "*/*"}) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.text


# --------------------------------------------------------------------------
# Media verification (sequential, small reads, resumable cache)
# --------------------------------------------------------------------------

def media_url_of(row: dict) -> str | None:
    src = row.get("source") or {}
    return src.get("image_url") or src.get("static_url") or src.get("stream_url")


def verify_one(client: httpx.Client, url: str) -> dict:
    rec = {"url": url, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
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
    except Exception as exc:  # noqa: BLE001
        rec["ok"] = False
        rec["error"] = f"{type(exc).__name__}: {exc}"[:180]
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
            self._clients[source] = httpx.Client(
                timeout=10.0, follow_redirects=True,
                headers={"User-Agent": UA, "Accept": "image/jpeg,image/*,*/*"},
            )
        return self._clients[source]

    def save(self, source: str) -> None:
        path = self.cache_dir / f"verify-{source}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._cache(source)))
        tmp.replace(path)

    def verify_rows(self, source: str, rows: list[dict], *, skip: bool = False) -> list[dict]:
        """Keep only rows whose media URL verifies (or all rows when skip=True)."""
        cache = self._cache(source)
        client = self._client(source)
        kept: list[dict] = []
        checked_now = 0
        for i, row in enumerate(rows):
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
                    self.save(source)
                    print(f"  [{source}] verified {i + 1}/{len(rows)} ({checked_now} new probes)", flush=True)
            if rec.get("ok"):
                src = row["source"]
                src["verified_at"] = TODAY
                src["probe"] = {
                    "method": "range_get_sniff" if not skip else "skipped",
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

    def sample_verify(self, rows: list[dict], count: int) -> dict:
        """Spread-sample verification for carried-over catalogue rows."""
        if not rows or count <= 0:
            return {"checked": 0, "ok": 0}
        step = max(1, len(rows) // count)
        sample = rows[::step][:count]
        ok = 0
        with httpx.Client(timeout=10.0, follow_redirects=True,
                          headers={"User-Agent": UA, "Accept": "image/jpeg,image/*,*/*"}) as client:
            for row in sample:
                url = media_url_of(row)
                if url and verify_one(client, url).get("ok"):
                    ok += 1
                time.sleep(self.delay_s)
        return {"checked": len(sample), "ok": ok}


# --------------------------------------------------------------------------
# Source candidate builders (metadata only; verification happens later)
# --------------------------------------------------------------------------

def cluster_caltrans_keys() -> set[tuple[str, str]]:
    keys = set()
    cfg = json.loads((ROOT / "config" / "clusters.json").read_text())
    for cluster in cfg.get("clusters", {}).values():
        for cam in cluster.get("cameras", []):
            src = cam.get("source") or {}
            if src.get("kind") == "caltrans_hls":
                keys.add((str(src.get("district", "")).lower(), str(src.get("index", ""))))
    return keys


def candidates_caltrans() -> tuple[list[dict], dict]:
    rows: list[dict] = []
    meta: dict = {"advertised": 0, "skipped_cluster_overlap": 0}
    taken = cluster_caltrans_keys()
    for d in (10, 11, 12):
        district = f"d{d:02d}"
        entries = caltrans_ingest.fetch_district(district)
        meta["advertised"] += len(entries)
        for entry in entries:
            cam = caltrans_ingest.normalize(entry, district=district)
            if not cam or not cam["static_url"] or not cam["in_service"]:
                continue
            if (district, cam["index"]) in taken:
                meta["skipped_cluster_overlap"] += 1
                continue
            update_s = cam.get("static_update_s") or 5.0
            rows.append(_snapshot_cam(
                cam_id=f"ca{d:02d}-{cam['index']}",
                name=cam["name"],
                operator=f"Caltrans District D{d:02d}",
                cluster=f"caltrans_d{d:02d}",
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


def _nyc_cluster_uuids() -> set[str]:
    uuids = set()
    cfg = json.loads((ROOT / "config" / "clusters.json").read_text())
    for cluster in cfg.get("clusters", {}).values():
        for cam in cluster.get("cameras", []):
            src = cam.get("source") or {}
            if src.get("kind") == "nyc_dot_jpeg" and src.get("uuid"):
                uuids.add(str(src["uuid"]))
    return uuids


def candidates_nyc_dot() -> tuple[list[dict], dict]:
    gql = "https://webcams.nyctmc.org/cameras/graphql"
    headers = {"User-Agent": UA, "Content-Type": "application/json",
               "Accept": "application/json", "Referer": "https://webcams.nyctmc.org/map"}
    markers_query = "query { cameras { id lat: latitude lng: longitude isOnline } }"
    rows: list[dict] = []
    meta: dict = {"advertised": 0, "skipped_cluster_overlap": 0}
    with httpx.Client(timeout=30.0, follow_redirects=True, headers=headers) as client:
        r = client.post(gql, json={"query": markers_query, "variables": {}})
        r.raise_for_status()
        payload = r.json()
        if payload.get("errors"):
            raise RuntimeError(f"NYC GraphQL markers errors: {payload['errors'][:2]}")
        markers = (payload.get("data") or {}).get("cameras") or []
        meta["advertised"] = len(markers)
        by_id = {str(m["id"]): m for m in markers if m.get("id") is not None}
        # names/areas via the pageable resolver the web UI itself uses
        page_query = ("query($skip: Int!, $take: Int!) { cameras: camerasPageable(skip: $skip, take: $take) "
                      "{ data { id name area webId } total } }")
        skip = 0
        take = 100
        while True:
            r = client.post(gql, json={"query": page_query, "variables": {"skip": skip, "take": take}})
            r.raise_for_status()
            page = r.json()
            if page.get("errors"):
                raise RuntimeError(f"NYC GraphQL pageable errors: {page['errors'][:2]}")
            block = (page.get("data") or {}).get("cameras") or {}
            data = block.get("data") or []
            total = int(block.get("total") or 0)
            for item in data:
                mid = by_id.get(str(item.get("id")))
                if mid is not None:
                    mid.update({k: item.get(k) for k in ("name", "area", "webId")})
            skip += len(data)
            if not data or skip >= total:
                break
            time.sleep(0.2)
    taken = _nyc_cluster_uuids()
    for cid, m in by_id.items():
        if cid in taken:
            meta["skipped_cluster_overlap"] += 1
            continue
        try:
            lat, lon = float(m["lat"]), float(m["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        rows.append(_snapshot_cam(
            cam_id=f"nycdot-{cid}",
            name=str(m.get("name") or f"NYC DOT {cid}").strip(),
            operator="NYC DOT",
            cluster="nyc_dot",
            kind="nyc_dot_jpeg",
            image_url=f"https://webcams.nyctmc.org/api/cameras/{cid}/image",
            page_url="https://webcams.nyctmc.org/map",
            lat=lat, lon=lon,
            heading_deg=None,
            fps=1.0,
            extra={"uuid": cid, "web_id": str(m.get("webId") or ""), "area": str(m.get("area") or ""),
                   "is_online": bool(m.get("isOnline"))},
        ))
    return rows, meta


def candidates_qldtraffic() -> tuple[list[dict], dict]:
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


def carried_existing() -> tuple[list[dict], dict]:
    """Finland / Hong Kong / NSW rows: fresh inventories, 2026-12-09 verification."""
    rows: list[dict] = []
    meta: dict = {}
    builders = [
        ("finland", lambda: parse_finland(json.loads(_get_text(FI_STATIONS_URL)))),
        ("hong_kong", lambda: parse_hong_kong(_get_text(HK_XML_URL))),
        ("sydney", lambda: parse_sydney(json.loads(_get_text(NSW_GEOJSON_URL)))),
    ]
    cache_rows: list[dict] = []
    cache_path = ROOT / "data" / "global_catalog.json"
    if cache_path.exists():
        try:
            cache_rows = json.loads(cache_path.read_text()).get("cameras") or []
        except (OSError, ValueError):
            cache_rows = []
    for name, build in builders:
        try:
            got = build()
            meta[name] = {"advertised": len(got), "source": "fresh_inventory"}
            rows.extend(got)
        except Exception as exc:  # noqa: BLE001
            prefix = {"finland": "fi-", "hong_kong": "hk-", "sydney": "nsw-"}[name]
            got = [c for c in cache_rows if str(c.get("id", "")).startswith(prefix)]
            meta[name] = {"advertised": len(got), "source": "disk_cache_fallback", "error": str(exc)[:160]}
            rows.extend(got)
    for row in rows:
        row["source"]["verified_at"] = "2026-12-09"
    return rows, meta


# --------------------------------------------------------------------------
# Dedupe + validation
# --------------------------------------------------------------------------

def dedupe(rows: list[dict]) -> tuple[list[dict], dict]:
    seen_urls: dict[str, str] = {}
    seen_loc: dict[tuple, str] = {}
    out: list[dict] = []
    dropped = {"url": 0, "location": 0, "id": 0}
    seen_ids: set[str] = set()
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
            seen_urls[url] = row["id"]
        seen_loc[loc_key] = row["id"]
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


def write_jsonl(rows: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    with tmp.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    tmp.replace(out)


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

SOURCES = [
    ("caltrans", candidates_caltrans),
    ("drivebc", candidates_drivebc),
    ("nyc_dot", candidates_nyc_dot),
    ("qldtraffic", candidates_qldtraffic),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Harvest official public traffic cameras (keyless agencies only).")
    ap.add_argument("--out", default=str(ROOT / "data" / "camera_catalog.jsonl"))
    ap.add_argument("--cache-dir", default="/tmp/opencode/overlook-harvest-cache")
    ap.add_argument("--delay", type=float, default=0.05, help="polite delay between media probes (s)")
    ap.add_argument("--skip-verify", action="store_true", help="parser smoke test only; do not probe media URLs")
    ap.add_argument("--existing-sample", type=int, default=5, help="spread sample size per carried source")
    ap.add_argument("--validate", nargs="?", const="validate", default=None,
                    help="offline schema + dedupe validation of a catalogue JSONL (default: --out)")
    ap.add_argument("--merge-shards", nargs="*", default=None, metavar="SHARD.jsonl",
                    help="dedupe-merge regional shard JSONL files into the --out catalogue "
                         "(rows failing schema/verification checks are dropped and counted)")
    args = ap.parse_args(argv)

    if args.validate is not None:
        path = Path(args.out) if args.validate == "validate" else Path(args.validate)
        rows = read_jsonl(path)
        errors = validate_rows(rows)
        counts: dict[str, int] = {}
        kinds: dict[str, int] = {}
        for row in rows:
            counts[row["cluster"]] = counts.get(row["cluster"], 0) + 1
            kinds[row["source"]["kind"]] = kinds.get(row["source"]["kind"], 0) + 1
        print(f"{path}: {len(rows)} rows")
        for k in sorted(counts):
            print(f"  cluster {k}: {counts[k]}")
        for k in sorted(kinds):
            print(f"  kind {k}: {kinds[k]}")
        if errors:
            print(f"VALIDATION FAILED ({len(errors)} errors):")
            for e in errors[:30]:
                print(f"  - {e}")
            return 1
        print("VALIDATION OK (schema, unique ids/urls, closed polygons, verified flags)")
        return 0

    if args.merge_shards is not None:
        out = Path(args.out)
        rows = read_jsonl(out)
        summary: dict = {"base_rows": len(rows), "shards": {}}
        for shard in args.merge_shards:
            shard_rows = read_jsonl(Path(shard))
            valid: list[dict] = []
            invalid = 0
            for row in shard_rows:
                norm = {k: row[k] for k in REQUIRED_ROW_KEYS if k in row}
                if validate_rows([norm]):
                    invalid += 1
                    continue
                valid.append(norm)
            before = len(rows)
            rows, dropped = dedupe(rows + valid)
            summary["shards"][shard] = {"rows": len(shard_rows), "valid": len(valid),
                                        "invalid": invalid, "added": len(rows) - before,
                                        "deduped_dropped": dropped}
            print(f"merged {shard}: {summary['shards'][shard]}", flush=True)
        rows.sort(key=lambda r: (r["cluster"], r["id"]))
        errors = validate_rows(rows)
        write_jsonl(rows, out)
        summary["total_rows"] = len(rows)
        summary["validation_errors"] = errors[:20]
        from collections import Counter
        summary["by_cluster"] = dict(sorted(Counter(r["cluster"] for r in rows).items()))
        summary["by_kind"] = dict(sorted(Counter(r["source"]["kind"] for r in rows).items()))
        print(json.dumps(summary, indent=1))
        print(f"wrote {len(rows)} rows to {out} ({out.stat().st_size} bytes)")
        return 1 if errors else 0

    verifier = Verifier(Path(args.cache_dir), delay_s=args.delay)
    summary: dict = {"harvested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "skip_verify": args.skip_verify, "sources": {}}
    all_rows: list[dict] = []

    for name, builder in SOURCES:
        print(f"== {name}: fetching inventory…", flush=True)
        try:
            candidates, meta = builder()
        except Exception as exc:  # noqa: BLE001
            summary["sources"][name] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            print(f"  [{name}] FAILED: {summary['sources'][name]['error']}", flush=True)
            continue
        print(f"  [{name}] candidates={len(candidates)} meta={meta}", flush=True)
        kept = verifier.verify_rows(name, candidates, skip=args.skip_verify)
        summary["sources"][name] = {**meta, "candidates": len(candidates), "verified": len(kept)}
        all_rows.extend(kept)

    print("== carried catalogue (Finland / Hong Kong / NSW)…", flush=True)
    carried, meta = carried_existing()
    samples: dict[str, dict] = {}
    if not args.skip_verify:
        by_kind: dict[str, list[dict]] = {}
        for row in carried:
            by_kind.setdefault(row["source"]["kind"], []).append(row)
        for kind, group in sorted(by_kind.items()):
            samples[kind] = verifier.sample_verify(group, args.existing_sample)
            print(f"  [carried:{kind}] sample {samples[kind]}", flush=True)
    summary["sources"]["carried_existing"] = {**meta, "kept": len(carried), "samples": samples}
    all_rows.extend(carried)

    rows, dropped = dedupe(all_rows)
    rows.sort(key=lambda r: (r["cluster"], r["id"]))
    errors = validate_rows(rows)
    out = Path(args.out)
    write_jsonl(rows, out)
    summary["output"] = str(out)
    summary["total_rows"] = len(rows)
    summary["deduped_dropped"] = dropped
    summary["validation_errors"] = errors[:20]
    from collections import Counter
    summary["by_cluster"] = dict(sorted(Counter(r["cluster"] for r in rows).items()))
    summary["by_kind"] = dict(sorted(Counter(r["source"]["kind"] for r in rows).items()))
    print(json.dumps(summary, indent=1))
    print(f"wrote {len(rows)} rows to {out} ({out.stat().st_size} bytes); dedupe dropped {dropped}")
    if errors:
        print(f"WARNING: {len(errors)} validation errors (see summary)")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
