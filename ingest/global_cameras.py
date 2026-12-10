"""Keyless global public traffic-camera catalogs and on-demand snapshot proxy.

Three public, keyless inventories feed the world globe alongside the verified
clusters in ``config/clusters.json``:

* Finland Fintraffic Digitraffic weathercams (GeoJSON stations, JPEG presets).
* Hong Kong TD traffic snapshot images (DATA.GOV.HK XML inventory, JPEGs).
* Transport for NSW Live Traffic cameras (GeoJSON, JPEGs).

Metadata is fetched rarely (startup + hourly, cached on disk) and snapshots are
fetched only when a viewer opens a camera, so steady-state load stays tiny.
Snapshot cadence is the operator's, not ours: Finland refreshes about every
5 minutes, Hong Kong and Sydney about every 1-2 minutes, NYC DOT about 1 fps
and Caltrans static images about every 5 s. The UI says so honestly.

    .venv/bin/python -m ingest.global_cameras
"""

from __future__ import annotations

import json
import math
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

from ingest.sources import ROOT

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
CATALOG_CACHE_PATH = ROOT / "data" / "global_catalog.json"

FI_STATIONS_URL = "https://tie.digitraffic.fi/api/weathercam/v1/stations"
FI_IMAGE_URL = "https://weathercam.digitraffic.fi/{preset}.jpg"
HK_XML_URL = "https://static.data.gov.hk/td/traffic-snapshot-images/code/Traffic_Camera_Locations_En.xml"
NSW_GEOJSON_URL = "https://data.livetraffic.com/cameras/traffic-cam.json"

# Finland stations are assigned to the nearest of these four cities.
FI_CITIES = [
    ("finland_helsinki", "Helsinki Road Cameras", "Helsinki", 60.1699, 24.9384),
    ("finland_tampere", "Tampere Road Cameras", "Tampere", 61.4978, 23.7610),
    ("finland_turku", "Turku Road Cameras", "Turku", 60.4518, 22.2666),
    ("finland_oulu", "Oulu Road Cameras", "Oulu", 65.0121, 25.4651),
]
HK_CLUSTER = ("hong_kong", "Hong Kong Traffic Cameras", "Hong Kong", 22.3193, 114.1694)
SYDNEY_CLUSTER = ("sydney", "Sydney / NSW Live Traffic", "Sydney", -33.8688, 151.2093)

EARTH_R = 6371008.8

# Minimum seconds between upstream snapshot fetches per camera, by source kind.
SNAPSHOT_MIN_INTERVAL_S = {
    "nyc_dot_jpeg": 5.0,
    "caltrans_hls": 10.0,
    "digitraffic_jpeg": 120.0,
    "hk_td_jpeg": 30.0,
    "nsw_jpeg": 60.0,
    # Merged regional catalogue kinds (data/camera_catalog.jsonl).
    "fl511_jpeg": 15.0,
    "tw_thb_jpeg": 15.0,
    "tw_freeway_jpeg": 15.0,
    "dgt_jpeg": 300.0,
    "ny511_snapshot": 15.0,
    "mn511_snapshot": 15.0,
    "cotrip_snapshot": 15.0,
    "drivebc_jpeg": 60.0,
    "vegvesen_jpeg": 60.0,
    "caltrans_jpeg": 15.0,
    "qldtraffic_jpeg": 60.0,
    "rws_jpeg": 20.0,
    "lyon_criter_jpeg": 120.0,
    "sg_lta_jpeg": 60.0,
}
# A held snapshot counts as the camera's live frame for this long after fetch.
SNAPSHOT_FRESH_WINDOW_S = {
    "nyc_dot_jpeg": 120.0,
    "caltrans_hls": 120.0,
    "digitraffic_jpeg": 600.0,
    "hk_td_jpeg": 300.0,
    "nsw_jpeg": 300.0,
    "fl511_jpeg": 120.0,
    "tw_thb_jpeg": 120.0,
    "tw_freeway_jpeg": 120.0,
    "dgt_jpeg": 900.0,
    "ny511_snapshot": 120.0,
    "mn511_snapshot": 120.0,
    "cotrip_snapshot": 120.0,
    "drivebc_jpeg": 600.0,
    "vegvesen_jpeg": 600.0,
    "caltrans_jpeg": 120.0,
    "qldtraffic_jpeg": 600.0,
    "rws_jpeg": 120.0,
    "lyon_criter_jpeg": 900.0,
    "sg_lta_jpeg": 600.0,
}

_DIRECTION_DEG = {
    "N": 0, "NORTH": 0, "NE": 45, "NORTH-EAST": 45, "NORTHEAST": 45,
    "E": 90, "EAST": 90, "SE": 135, "SOUTH-EAST": 135, "SOUTHEAST": 135,
    "S": 180, "SOUTH": 180, "SW": 225, "SOUTH-WEST": 225, "SOUTHWEST": 225,
    "W": 270, "WEST": 270, "NW": 315, "NORTH-WEST": 315, "NORTHWEST": 315,
    "N-W": 315, "S-W": 225, "N-E": 45, "S-E": 135,
}


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def _offset(lat: float, lon: float, dx_m: float, dy_m: float) -> list[float]:
    dlat = dy_m / 111320.0
    dlon = dx_m / (111320.0 * max(0.05, math.cos(math.radians(lat))))
    return [round(lon + dlon, 7), round(lat + dlat, 7)]


def ground_polygon(lat: float, lon: float, heading_deg: float | None, fov_deg: float = 52.0) -> list[list[float]]:
    """Closed ground ring: a view cone when heading is known, else a small disc."""
    if heading_deg is None:
        pts = [_offset(lat, lon, 45 * math.cos(a), 45 * math.sin(a)) for a in [i * math.pi / 3 for i in range(6)]]
    else:
        pts = [[lon, lat]]
        for frac in (-0.5, -0.25, 0.0, 0.25, 0.5):
            ang = math.radians(heading_deg + frac * fov_deg)
            pts.append(_offset(lat, lon, 60 * math.sin(ang), 60 * math.cos(ang)))
    pts.append(pts[0])
    return pts


def _snapshot_cam(*, cam_id, name, operator, cluster, kind, image_url, page_url,
                  lat, lon, heading_deg=None, fps=0.2, extra=None) -> dict:
    source = {
        "kind": kind,
        "image_url": image_url,
        "page_url": page_url,
        "fps": fps,
        "proxy_required": False,
        "verified_live": True,
        "snapshot_only": True,
    }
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
    }


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")
    return slug[:60] or "camera"


def parse_finland(payload: dict) -> list[dict]:
    """Digitraffic GeoJSON -> snapshot cameras (first preset per station)."""
    out: list[dict] = []
    seen: set[str] = set()
    for feat in payload.get("features") or []:
        props = feat.get("properties") or {}
        presets = props.get("presets") or []
        if not presets:
            continue
        preset = next((p for p in presets if p.get("inCollection")), presets[0])
        preset_id = str(preset.get("id") or "")
        if not preset_id or preset_id in seen:
            continue
        coords = ((feat.get("geometry") or {}).get("coordinates") or [])
        if len(coords) < 2:
            continue
        lon, lat = float(coords[0]), float(coords[1])
        cluster = min(FI_CITIES, key=lambda c: _haversine_m(lat, lon, c[3], c[4]))[0]
        seen.add(preset_id)
        raw_name = str(props.get("name") or preset_id).replace("_", " ").strip()
        out.append(_snapshot_cam(
            cam_id=f"fi-{preset_id}",
            name=raw_name,
            operator="Fintraffic Finland",
            cluster=cluster,
            kind="digitraffic_jpeg",
            image_url=FI_IMAGE_URL.format(preset=preset_id),
            page_url="https://www.digitraffic.fi/",
            lat=lat, lon=lon,
            extra={"preset_id": preset_id, "station_id": str(props.get("id") or feat.get("id") or "")},
        ))
    return out


def parse_hong_kong(xml_text: str) -> list[dict]:
    """DATA.GOV.HK Traffic_Camera_Locations_En.xml -> snapshot cameras."""
    out: list[dict] = []
    seen: set[str] = set()
    root = ET.fromstring(xml_text)
    for img in root.findall("image"):
        key = (img.findtext("key") or "").strip()
        url = (img.findtext("url") or "").strip()
        if not key or not url or key in seen:
            continue
        try:
            lat, lon = float(img.findtext("latitude")), float(img.findtext("longitude"))
        except (TypeError, ValueError):
            continue
        desc = (img.findtext("description") or key).strip()
        desc = re.sub(r"\s*\[[^\]]+\]\s*$", "", desc).strip() or key
        seen.add(key)
        out.append(_snapshot_cam(
            cam_id=f"hk-{key}",
            name=desc,
            operator="Hong Kong TD",
            cluster=HK_CLUSTER[0],
            kind="hk_td_jpeg",
            image_url=url,
            page_url="https://tdcctv.data.one.gov.hk/",
            lat=lat, lon=lon,
            extra={
                "camera_key": key,
                "region": (img.findtext("region") or "").strip(),
                "district": (img.findtext("district") or "").strip(),
            },
        ))
    return out


def parse_sydney(payload: dict) -> list[dict]:
    """TfNSW Live Traffic GeoJSON -> snapshot cameras."""
    out: list[dict] = []
    seen: set[str] = set()
    for feat in payload.get("features") or []:
        props = feat.get("properties") or {}
        url = str(props.get("href") or "")
        coords = ((feat.get("geometry") or {}).get("coordinates") or [])
        if not url or len(coords) < 2:
            continue
        slug = _slug(Path(url).stem)
        cam_id = f"nsw-{slug}"
        if cam_id in seen:
            continue
        seen.add(cam_id)
        lon, lat = float(coords[0]), float(coords[1])
        raw_dir = str(props.get("direction") or "").strip().upper()
        heading = _DIRECTION_DEG.get(raw_dir)
        out.append(_snapshot_cam(
            cam_id=cam_id,
            name=str(props.get("title") or slug).strip(),
            operator="TfNSW Sydney",
            cluster=SYDNEY_CLUSTER[0],
            kind="nsw_jpeg",
            image_url=url,
            page_url="https://www.livetraffic.com/traffic-cameras",
            lat=lat, lon=lon,
            heading_deg=heading,
            extra={
                "region": str(props.get("region") or ""),
                "view": str(props.get("view") or ""),
            },
        ))
    return out


def cluster_meta_for(cluster_id: str, camera_count: int) -> dict:
    table = {c[0]: c for c in FI_CITIES}
    table[HK_CLUSTER[0]] = HK_CLUSTER
    table[SYDNEY_CLUSTER[0]] = SYDNEY_CLUSTER
    if cluster_id in table:
        cid, name, city, lat, lon = table[cluster_id]
    elif cluster_id.startswith("finland_"):
        cid, name, city, lat, lon = cluster_id, cluster_id.title(), "Finland", 60.17, 24.94
    else:
        cid, name, city, lat, lon = cluster_id, cluster_id, cluster_id, 0.0, 0.0
    country = {"finland_helsinki": "FI", "finland_tampere": "FI", "finland_turku": "FI",
               "finland_oulu": "FI", "hong_kong": "HK", "sydney": "AU"}.get(cluster_id, "")
    descriptions = {
        "hong_kong": "Hong Kong Transport Department traffic snapshot cameras. Images refresh about every 1-2 minutes and are fetched on demand.",
        "sydney": "Transport for NSW Live Traffic cameras. Images refresh about every 1-2 minutes and are fetched on demand.",
    }
    if cluster_id.startswith("finland_"):
        desc = "Fintraffic Finland road weather cameras. Images refresh about every 5 minutes and are fetched on demand."
    else:
        desc = descriptions.get(cluster_id, "Public road cameras fetched on demand.")
    return {
        "id": cid,
        "name": name,
        "city": city,
        "country": country,
        "center": {"lat": lat, "lon": lon},
        "corridor_m": 25000,
        "camera_count": camera_count,
        "hd_camera_count": 0,
        "tiers": ["snapshot"],
        "description": desc,
    }


def build_catalog(finland: dict, hong_kong_xml: str, sydney: dict, fetched_at: float | None = None) -> dict:
    cameras = parse_finland(finland) + parse_hong_kong(hong_kong_xml) + parse_sydney(sydney)
    counts: dict[str, int] = {}
    for cam in cameras:
        counts[cam["cluster"]] = counts.get(cam["cluster"], 0) + 1
    clusters = [cluster_meta_for(cid, counts.get(cid, 0)) for cid in
                [c[0] for c in FI_CITIES] + [HK_CLUSTER[0], SYDNEY_CLUSTER[0]] if counts.get(cid)]
    return {"fetched_at": fetched_at or time.time(), "clusters": clusters, "cameras": cameras}


def _get_text(url: str, timeout: float) -> str:
    with httpx.Client(timeout=timeout, follow_redirects=True,
                      headers={"User-Agent": UA, "Accept": "*/*"}) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.text


def fetch_catalog(timeout: float = 30.0) -> dict:
    """Fetch all three keyless inventories. Raises if any source fails."""
    finland = json.loads(_get_text(FI_STATIONS_URL, timeout))
    hk_xml = _get_text(HK_XML_URL, timeout)
    sydney = json.loads(_get_text(NSW_GEOJSON_URL, timeout))
    return build_catalog(finland, hk_xml, sydney)


def save_catalog_cache(payload: dict, path: Path | None = None) -> None:
    path = path or CATALOG_CACHE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload))
    tmp.replace(path)


def load_catalog_cache(path: Path | None = None) -> dict | None:
    path = path or CATALOG_CACHE_PATH
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not payload.get("cameras"):
        return None
    return payload


def snapshot_url(source: dict) -> str | None:
    """Upstream JPEG URL for a camera source, or None when it has no still image."""
    kind = source.get("kind")
    if kind in ("nyc_dot_jpeg", "digitraffic_jpeg", "hk_td_jpeg", "nsw_jpeg"):
        return source.get("image_url")
    if kind == "caltrans_hls":
        return source.get("static_url")
    if kind and "mjpeg" in kind:
        # One long-lived multipart stream; a still grab would block the proxy.
        return None
    if source.get("snapshot_only") and source.get("image_url"):
        return source.get("image_url")
    return None


def source_link_for(source: dict, cam: dict | None = None) -> tuple[str, str]:
    """Human agency label + clickable external page for a camera source."""
    cam = cam or {}
    kind = source.get("kind") or ""
    if source.get("page_url"):
        label = {
            "digitraffic_jpeg": "Fintraffic Finland",
            "hk_td_jpeg": "Hong Kong TD",
            "nsw_jpeg": "TfNSW Sydney",
            "fl511_jpeg": "Florida 511",
            "tw_thb_jpeg": "Taiwan Highway Bureau",
            "tw_freeway_jpeg": "Taiwan Freeway Bureau",
            "dgt_jpeg": "Spain DGT",
            "ny511_snapshot": "New York 511",
            "mn511_snapshot": "Minnesota 511",
            "cotrip_snapshot": "Colorado COtrip",
            "drivebc_jpeg": "DriveBC",
            "vegvesen_jpeg": "Statens vegvesen",
            "caltrans_jpeg": "Caltrans",
            "qldtraffic_jpeg": "QLDTraffic",
            "rws_jpeg": "Rijkswaterstaat",
            "lyon_criter_jpeg": "Lyon Metropole",
            "sg_lta_jpeg": "Singapore LTA",
        }.get(kind) or cam.get("operator") or "Public feed"
        return label, str(source["page_url"])
    if kind == "nyc_dot_jpeg":
        return "NYC DOT", "https://webcams.nyctmc.org/"
    if kind == "caltrans_hls":
        district = str(source.get("district") or "d12").lower()
        return f"Caltrans {district.upper()}", (
            f"https://cwwp2.dot.ca.gov/data/{district}/cctv/cctvStatus{district.upper()}.json"
        )
    if kind == "youtube_hls":
        return "YouTube Live", str(source.get("watch_url") or "https://www.youtube.com/")
    return str(cam.get("operator") or "Public feed"), str(source.get("image_url") or "")


def fetch_snapshot(source: dict, timeout: float = 12.0, transport=None) -> bytes:
    """Fetch one live JPEG snapshot for a camera source. Raises RuntimeError."""
    url = snapshot_url(source)
    if not url:
        raise RuntimeError(f"no snapshot URL for kind {source.get('kind')!r}")
    headers = {"User-Agent": UA, "Accept": "image/jpeg,image/*,*/*"}
    if source.get("kind") == "nsw_jpeg":
        headers["Referer"] = "https://www.livetraffic.com/"
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers,
                          transport=transport) as client:
            r = client.get(url)
            r.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"snapshot fetch failed: {exc}") from exc
    data = r.content
    is_jpeg = data.startswith(b"\xff\xd8")
    is_png = data.startswith(b"\x89PNG")
    if len(data) < 1500 or not (is_jpeg or is_png):
        raise RuntimeError(f"snapshot is not a JPEG/PNG ({len(data)} bytes, {r.headers.get('content-type')!r})")
    if len(data) > 8_000_000:
        raise RuntimeError(f"snapshot too large ({len(data)} bytes)")
    return data


def _cli() -> int:
    started = time.time()
    catalog = fetch_catalog()
    counts: dict[str, int] = {}
    sample_by_kind: dict[str, dict] = {}
    for cam in catalog["cameras"]:
        counts[cam["cluster"]] = counts.get(cam["cluster"], 0) + 1
        sample_by_kind.setdefault(cam["source"]["kind"], cam)
    print(f"fetched {len(catalog['cameras'])} cameras in {time.time() - started:.1f}s")
    for cid, n in sorted(counts.items()):
        print(f"  {cid}: {n}")
    for kind, cam in sorted(sample_by_kind.items()):
        data = fetch_snapshot(cam["source"])
        print(f"  snapshot {kind}: {cam['id']} -> {len(data)} bytes JPEG ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
