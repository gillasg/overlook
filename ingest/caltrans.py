"""Caltrans closed-circuit TV adapter (keyless, direct egress).

Caltrans publishes one JSON status file per district and a Wowza HLS playlist per camera.
The JSON is advisory only: roughly a third of advertised playlists are dead, so every
camera that enters ``config/clusters.json`` was first probed with ffprobe and the probe
result is stored on the camera itself.

    .venv/bin/python -m ingest.caltrans --district d12 --radius 1800

The adapter never trusts ``recordTimestamp`` (some districts advertise streams that are
months stale). It parses the playlist and reads one short segment, like every other live
source in Overlook.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Iterable

import httpx

from .hls import GenericHLSStream, run_command

JSON_URL = "https://cwwp2.dot.ca.gov/data/{district}/cctv/cctvStatus{district_upper}.json"
STATIC_HOST = "https://cwwp2.dot.ca.gov"
UA = "Mozilla/5.0 (X11; Linux x86_64) Overlook/0.3 (+https://cwwp2.dot.ca.gov)"
DISTRICT_RE = re.compile(r"^d(?:[1-9]|1[0-2])$")
EARTH_R = 6371008.8


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def district_json_url(district: str) -> str:
    d = district.lower()
    if not DISTRICT_RE.match(d):
        raise ValueError(f"invalid Caltrans district {district!r}")
    return JSON_URL.format(district=d, district_upper=d.upper())


def fetch_district(district: str, timeout: float = 45.0) -> list[dict]:
    """Fetch and unwrap a district status file. Districts 1-9 currently return HTTP 500."""
    with httpx.Client(timeout=timeout, headers={"User-Agent": UA}) as client:
        r = client.get(district_json_url(district))
        r.raise_for_status()
        payload = r.json()
    return list(payload.get("data") or [])


def normalize(entry: dict, *, district: str) -> dict | None:
    """Flatten one ``cctv`` record, or ``None`` when it cannot be georeferenced."""
    cctv = entry.get("cctv") or {}
    loc = cctv.get("location") or {}
    try:
        lat = float(loc["latitude"])
        lon = float(loc["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    image = cctv.get("imageData") or {}
    static = image.get("static") or {}
    static_url = static.get("currentImageURL")
    if static_url and static_url.startswith("/"):
        static_url = STATIC_HOST + static_url
    return {
        "district": district.lower(),
        "index": str(cctv.get("index") or ""),
        "name": loc.get("locationName") or f"Caltrans {district.upper()} camera {cctv.get('index')}",
        "lat": lat,
        "lon": lon,
        "direction": (loc.get("direction") or "").strip(),
        "route": (loc.get("route") or "").strip(),
        "county": (loc.get("county") or "").strip(),
        "nearby": (loc.get("nearbyPlace") or "").strip(),
        "elevation_m": _float_or_none(loc.get("elevation")),
        "record_epoch": _float_or_none((cctv.get("recordTimestamp") or {}).get("recordEpoch")),
        "in_service": str(cctv.get("inService", "true")).lower() == "true",
        "stream_url": image.get("streamingVideoURL"),
        "static_url": static_url,
        "static_update_s": _float_or_none(static.get("currentImageUpdateFrequency")),
    }


def _float_or_none(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def cameras_near(
    district: str,
    lat: float,
    lon: float,
    radius_m: float,
    entries: Iterable[dict] | None = None,
) -> list[dict]:
    """Georeferenced cameras inside ``radius_m`` of a centre, nearest first."""
    rows = []
    for entry in entries if entries is not None else fetch_district(district):
        cam = normalize(entry, district=district)
        if not cam:
            continue
        cam["distance_m"] = round(_haversine_m(lat, lon, cam["lat"], cam["lon"]), 1)
        if cam["distance_m"] <= radius_m:
            rows.append(cam)
    return sorted(rows, key=lambda c: c["distance_m"])


def probe_hls(url: str, timeout: float = 18.0) -> dict:
    """ffprobe one playlist. Returns the verified stream facts or ``ok: False``."""
    if not url:
        return {"ok": False, "error": "no stream url"}
    try:
        proc = run_command(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,r_frame_rate,codec_name",
                "-of",
                "json",
                "-rw_timeout",
                str(int(timeout * 1_000_000)),
                url,
            ],
            timeout=timeout + 6,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:240]}
    if proc.returncode != 0:
        return {"ok": False, "error": proc.stderr.strip()[-240:] or "ffprobe failed"}
    try:
        streams = json.loads(proc.stdout or "{}").get("streams") or []
    except json.JSONDecodeError:
        return {"ok": False, "error": "ffprobe returned invalid JSON"}
    if not streams or not streams[0].get("width"):
        return {"ok": False, "error": "no video stream"}
    stream = streams[0]
    return {
        "ok": True,
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": _parse_rate(stream.get("r_frame_rate")),
        "codec": stream.get("codec_name"),
        "checked_at": _now_iso(),
    }


def _parse_rate(rate: str | None) -> float | None:
    if not rate:
        return None
    try:
        num, _, den = rate.partition("/")
        return round(float(num) / float(den or 1), 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _now_iso() -> str:
    import time

    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def probe_cameras(cameras: list[dict], max_workers: int = 8, timeout: float = 15.0) -> list[dict]:
    """Attach a live ``probe`` to every camera; drop the ones whose playlist is dead."""
    import concurrent.futures

    def one(cam: dict) -> dict:
        probe = probe_hls(cam.get("stream_url") or "", timeout=timeout)
        return {**cam, "probe": probe}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        results = list(pool.map(one, cameras))
    return [c for c in results if c["probe"].get("ok")]


class CaltransHLSStream(GenericHLSStream):
    """Direct/keyless Caltrans Wowza HLS reader."""

    def __init__(self, camera: dict, *, fps: float = 2.0, width: int | None = 960, status=None):
        super().__init__(camera, proxy=None, fps=fps, width=width, status=status)
        self.status.kind = "caltrans_hls"


def fetch_static(camera: dict, timeout: float = 20.0) -> bytes:
    """The 5 s static JPEG fallback (used only when a playlist is genuinely unavailable)."""
    url = camera.get("source", {}).get("static_url")
    if not url:
        raise RuntimeError(f"camera {camera['id']} has no static_url")
    with httpx.Client(timeout=timeout, headers={"User-Agent": UA}) as client:
        r = client.get(url)
        r.raise_for_status()
        if "image" not in r.headers.get("content-type", ""):
            raise RuntimeError(f"unexpected content-type {r.headers.get('content-type')!r}")
        return r.content


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Probe Caltrans district feeds.")
    ap.add_argument("--district", default="d12")
    ap.add_argument("--lat", type=float, default=None)
    ap.add_argument("--lon", type=float, default=None)
    ap.add_argument("--radius", type=float, default=1800)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    entries = fetch_district(args.district)
    if args.lat is not None and args.lon is not None:
        cams = cameras_near(args.district, args.lat, args.lon, args.radius, entries)
    else:
        cams = [c for c in (normalize(e, district=args.district) for e in entries) if c]
    live = probe_cameras(cams, timeout=15)
    payload = {"district": args.district, "probed_at": _now_iso(), "live": live, "count": len(live)}
    if args.out:
        Path(args.out).write_text(json.dumps(payload, indent=1) + "\n")
    print(f"{len(live)}/{len(cams)} live in {args.district}")
    for cam in live:
        p = cam["probe"]
        print(f"  {cam['index']:>4} {cam['distance_m'] if 'distance_m' in cam else '-':>6}m "
              f"{p['width']}x{p['height']}@{p['fps']} {cam['direction']:<6} {cam['name'][:70]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
