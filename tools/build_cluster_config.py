#!/usr/bin/env python3
"""Build ``config/clusters.json`` from the verified live-feed registry.

Every camera below was probed on 2026-12-06 (see ../docs/cctv-live-feeds-audit.md).
YouTube IDs are live 1920x1080@30 feeds (Duffy Square is @60). NYC DOT UUIDs come from
the keyless ``webcams.nyctmc.org/api/cameras`` inventory and are the 14 cameras within
300 m of Times Square.

Run from the repo root:

    .venv/bin/python tools/build_cluster_config.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.geo import CameraPose, fov_polygon, pose_homography_pairs  # noqa: E402

AUDIT = "../docs/cctv-live-feeds-audit.md"
FEED_REGISTRY = "../docs/feed-registry.md"

# Caltrans live HLS cameras, probed with ffprobe on 2026-12-08. Only playlists that
# returned a real video stream are listed; the district JSON advertises many dead ones.
# Fields: id, name, lat, lon, direction, route, width, height, fps, stream, static
CALTRANS_D12 = [
    ("ca-423", "I-5 NB just south of SR-57/SR-22", 33.79172, -117.889751, "North", "I-5",
     1280, 720, 30.0, "https://wzmedia.dot.ca.gov/D12/NB5SO57&22.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d12/cctv/image/i5904nbi5jsosr57sr22/i5904nbi5jsosr57sr22.jpg"),
    ("ca-110", "I-5 Orangewood Avenue", 33.79587, -117.89512, "South", "I-5",
     1280, 720, 30.0, "https://wzmedia.dot.ca.gov/D12/SB5Orangewood.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d12/cctv/image/i5110orangewoodavenue/i5110orangewoodavenue.jpg"),
    ("ca-441", "SR-57 Chapman", 33.787866, -117.879851, "North", "SR-57",
     1280, 720, 25.0, "https://wzmedia.dot.ca.gov/D12/NB57ChapmanOrange.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d12/cctv/image/sr57546chapman/sr57546chapman.jpg"),
    ("ca-174", "SR-57 Orangewood Avenue Onramp", 33.795003, -117.877786, "North", "SR-57",
     1280, 720, 30.0, "https://wzmedia.dot.ca.gov/D12/NB57Orangewood.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d12/cctv/image/sr57174orangewoodavenueonramp/sr57174orangewoodavenueonramp.jpg"),
    ("ca-33", "SR-22 City Drive", 33.779268, -117.890292, "West", "SR-22",
     768, 432, 25.0, "https://wzmedia.dot.ca.gov/D12/WB22CITYDR.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d12/cctv/image/sr2233citydrive/sr2233citydrive.jpg"),
    ("ca-3", "SR-57 at SR-22", 33.783174, -117.879614, "West", "SR-57",
     1280, 720, 30.0, "https://wzmedia.dot.ca.gov/D12/NB57NO_RTE22.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d12/cctv/image/sr5712sr22/sr5712sr22.jpg"),
    ("ca-393", "I-5 Katella & Anaheim Way", 33.803386, -117.900804, "North", "I-5",
     1280, 720, 25.0, "https://wzmedia.dot.ca.gov/D12/NB5KatellaAve.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d12/cctv/image/i5530katellaanaheimway/i5530katellaanaheimway.jpg"),
]

CALTRANS_D11 = [
    ("sd-159", "I-905 Sanyo Avenue 1", 32.56381, -116.94141, "East", "SR-905",
     1280, 1024, 30.0, "https://wzmedia.dot.ca.gov/D11/C159_EB_11_at_Sanyo_Ave_1.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c159i905sanyoavenue1/c159i905sanyoavenue1.jpg"),
    ("sd-160", "I-905 Sanyo Avenue 2", 32.563808, -116.941412, "East", "SR-905",
     1280, 1024, 30.0, "https://wzmedia.dot.ca.gov/D11/C160_EB_11_at_Sanyo_Ave_2.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c160i905sanyoavenue2/c160i905sanyoavenue2.jpg"),
    ("sd-552", "SR-125 southbound at SR-11", 32.565022, -116.948711, "South", "SR-125",
     640, 480, 20.0, "https://wzmedia.dot.ca.gov/D11/C295_SB_125_JEO_11_B.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c295sb125jeo11/c295sb125jeo11.jpg"),
    ("sd-100", "I-905 Siempre Viva (bottom)", 32.55579, -116.93958, "West", "SR-905",
     640, 480, 20.0, "https://wzmedia.dot.ca.gov/D11/C100_WB_905_at_Siempre_Viva_bot.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c100i905siemprevivat/c100i905siemprevivat.jpg"),
    ("sd-250", "I-905 Siempre Viva (B)", 32.55579, -116.93958, "West", "SR-905",
     640, 480, 20.0, "https://wzmedia.dot.ca.gov/D11/C250_WB_905_at_Siempre_Viva_bot.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c250i905semprevivab/c250i905semprevivab.jpg"),
    ("sd-550", "SR-125 northbound at Otay Mesa Rd.", 32.56786, -116.947778, "North", "SR-125",
     640, 480, 20.0, "https://wzmedia.dot.ca.gov/D11/C293_SB_125_JEO_Otay_Mesa_Rd.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c293nb125atotaymesard/c293nb125atotaymesard.jpg"),
    ("sd-549", "SR-125 southbound at Otay Mesa Rd.", 32.567791, -116.950265, "South", "SR-125",
     640, 480, 20.0, "https://wzmedia.dot.ca.gov/D11/C292_NB_125_JEO_Otay_Mesa_Rd.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c292sb125atotaymesard/c292sb125atotaymesard.jpg"),
    ("sd-167", "I-905 at SR-11 Enrico Fermi 1", 32.56464, -116.92824, "West", "SR-905",
     1280, 1024, 30.0, "https://wzmedia.dot.ca.gov/D11/C167_WB_11_at_Enrico_Fermi_1.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c167wb905sr11enricofermi1/c167wb905sr11enricofermi1.jpg"),
    ("sd-168", "I-905 at SR-11 Enrico Fermi 2", 32.56465, -116.92822, "West", "SR-905",
     1280, 1024, 30.0, "https://wzmedia.dot.ca.gov/D11/C168_WB_11_at_Enrico_Fermi_2.stream/playlist.m3u8",
     "https://cwwp2.dot.ca.gov/data/d11/cctv/image/c168wb905sr11enricofermi2/c168wb905sr11enricofermi2.jpg"),
]

DIRECTIONS = {"North": 0, "Northeast": 45, "East": 90, "Southeast": 135,
              "South": 180, "Southwest": 225, "West": 270, "Northwest": 315}

# ---------------------------------------------------------------------------
# Raw verified registry
# ---------------------------------------------------------------------------

SHINJUKU = [
    # id, display name, operator, video id, lat, lon, heading, fov, height
    ("shinjuku-oguard", "O-guard Crossing", "Tokyo Shinjuku Live Ch", "6dp-bvQ7RWo",
     35.6935, 139.7003, 25, 72, 14),
    ("shinjuku-kabukicho-cross", "Kabukicho Crossing (4K)", "Teikei", "ErHJBXTmm2Q",
     35.6951, 139.7018, 215, 68, 16),
    ("shinjuku-kabukicho-2", "Kabukicho Live II", "Kabukicho Live Channel II", "gFRtAAmiFbE",
     35.6949, 139.7026, 250, 68, 15),
    ("shinjuku-kabukicho-5", "Kabukicho 5-chome / Yasukuni-dori", "Teikei", "gTO_FJzv70k",
     35.6939, 139.7032, 300, 70, 18),
    ("shinjuku-pepe", "Seibu-Shinjuku / Pepe Crossing", "info shinjuku", "lA6TaaMGgDo",
     35.6957, 139.6997, 120, 70, 12),
    ("shinjuku-jr-omoide", "JR Shinjuku / Omoide Yokocho", "Tokyo Shinjuku Live Ch", "GLQhbRGv5qU",
     35.6927, 139.6993, 60, 66, 12),
    ("shinjuku-east-cat", "Shinjuku East Exit (Cat View)", "Cross Shinjuku Vision", "Zhmmh7l6KEw",
     35.6919, 139.7010, 90, 64, 20),
    ("shinjuku-station-tbs", "Shinjuku Station South (TBS)", "TBS NEWS DIG", "u7kCTaCX_J4",
     35.6906, 139.7005, 45, 62, 24),
]

TIMES_SQUARE_YT = [
    ("ts-youtube-north", "Times Square North (TKTS)", "EarthCam", "ZxCeWQ3Lcig",
     40.7575, -73.9860, 20, 64, 18),
    ("ts-youtube-crossroads", "Times Square Crossroads", "EarthCam", "KHy_n-EMWY8",
     40.7580, -73.9855, 0, 68, 20),
    ("ts-youtube-duffy", "Duffy Square 4K (60 fps)", "AE Signage", "pv-2pVViNwc",
     40.7590, -73.9845, 200, 62, 22),
    ("ts-youtube-skyline", "Times Square (SkylineWebcams)", "SkylineWebcams", "pnpJZF1x0YA",
     40.7589, -73.9856, 190, 66, 24),
]

# The 14 NYC DOT cameras within 300 m of Times Square (name, uuid, lat, lon, heading).
NYC_DOT = [
    ("Broadway @ 45 St", "053e8995-f8cb-4d02-a659-70ac7c7da5db",
     40.757953, -73.985490, 10),
    ("Broadway @ 46 St - Quad South", "1927b469-e2dc-4943-a70c-e6e52fd4c48c",
     40.758692, -73.985371, 170),
    ("Broadway @ 46 St - Quad East", "dbbf45f6-7d87-46fa-825f-454a7e2bbcad",
     40.758700, -73.985348, 95),
    ("Broadway @ 46 Street", "76faba94-f9e5-42d7-981e-0cbbbfd4bc21",
     40.758711, -73.985366, 5),
    ("Broadway @ 46 St - Quad West", "8cd15417-5b79-4065-9165-4b6ff0ff3f53",
     40.758720, -73.985390, 275),
    ("Broadway @ 46 St - Quad North", "f3d82b25-6b10-44c7-ae89-30df075a7ac8",
     40.758722, -73.985360, 350),
    ("Broadway @ 46 St", "0c9a2836-c408-48d3-85c7-1977c33d9133",
     40.758741, -73.985437, 175),
    ("7 Ave @ 44 St", "19789499-03ac-45de-9401-a7a71ea60d1e",
     40.757360, -73.986000, 5),
    ("7 Ave @ 43 St - PTZ", "bc2fd2da-1d56-46fa-a1ab-8674fac93877",
     40.756707, -73.986442, 185),
    ("Broadway @ 43 St", "d8122408-7092-41ba-a9db-ef8847edeaef",
     40.756583, -73.986156, 175),
    ("7 Ave @ 43 St", "45cb119b-0e4a-442e-9410-b810ab8c255d",
     40.756691, -73.986476, 5),
    ("7 Ave @ 42 St", "bca4a4b0-d73f-4937-9301-85ff8293bd94",
     40.756090, -73.986900, 5),
    ("Broadway @ 42 St", "9565e94d-66f2-4965-9c13-82d5500d6cfd",
     40.755809, -73.986412, 175),
    ("8 Ave @ 44 St", "5c505897-b475-4359-897d-b064bdb9feef",
     40.758510, -73.988800, 180),
]

SHIBUYA = [
    ("shibuya-center-gai-arch", "Center-gai Main Arch", "Shibuya Center Shopping Street",
     "d1JuNg7knNo", 35.65970, 139.69920, 302, 74, 9, True),
    ("shibuya-abc-mart", "Center-gai ABC-Mart", "Shibuya Television",
     "3behx6F6A_U", 35.66030, 139.69840, 302, 70, 8, False),
    ("shibuya-mcdonalds", "Center-gai McDonald's", "Shibuya Center Shopping Street",
     "EaRgJQ--2eE", 35.66070, 139.69795, 302, 70, 9, False),
    ("shibuya-inokashira", "Inokashira-dori", "Shibuya Center Shopping Street",
     "Xy2sLEMEj5Y", 35.66040, 139.69860, 20, 68, 10, False),
]

COUNTER_ROI = [0.330, 0.795, 0.900, 0.975]  # x1, y1, x2, y2 normalized, verified on a live frame


def make_camera(
    cam_id: str,
    name: str,
    operator: str,
    source: dict,
    lat: float,
    lon: float,
    heading: float,
    fov: float,
    height: float,
    image_w: int,
    image_h: int,
    pitch: float,
    extra: dict | None = None,
) -> dict:
    pose = CameraPose(
        lat=lat,
        lon=lon,
        height_m=height,
        heading_deg=heading,
        fov_deg=fov,
        pitch_deg=pitch,
        image_w=image_w,
        image_h=image_h,
    )
    pixel_pts, gps_pts = pose_homography_pairs(pose)
    cam = {
        "id": cam_id,
        "name": name,
        "operator": operator,
        "source": source,
        "lat": lat,
        "lon": lon,
        "heading_deg": heading,
        "fov_deg": fov,
        "pose": {
            "height_m": height,
            "pitch_deg": pitch,
            "image_w": image_w,
            "image_h": image_h,
        },
        "camera_fov_polygon": fov_polygon(pose, radius_m=50.0),
        "homography": {
            "pixel_pts": pixel_pts,
            "gps_pts": gps_pts,
            "reprojection_rmse_m": 0.0,
            "method": "pose-derived",
            "verified": False,
            "notes": (
                "Flat-ground projection derived from hand-placed camera pose. "
                "Run tools/calibrate_homography.py with 4 real landmarks before claiming "
                "metre accuracy."
            ),
        },
        "calibration": {
            "status": "pose-derived",
            "verified": False,
            "method": "4-point ground plane from pose",
        },
    }
    if extra:
        cam.update(extra)
    return cam


def yt_source(video_id: str, fps: int = 30, quality: str = "1080p") -> dict:
    return {
        "kind": "youtube_hls",
        "video_id": video_id,
        "watch_url": f"https://www.youtube.com/watch?v={video_id}",
        "quality": quality,
        "fps": fps,
        "segment_seconds": 5,
        "proxy_required": True,
        "verified_live": True,
    }


def dot_source(uuid: str) -> dict:
    return {
        "kind": "nyc_dot_jpeg",
        "uuid": uuid,
        "image_url": f"https://webcams.nyctmc.org/api/cameras/{uuid}/image",
        "fps": 1,
        "proxy_required": False,
        "verified_live": True,
    }


def caltrans_source(
    district: str,
    index: str,
    stream_url: str,
    static_url: str,
    width: int,
    height: int,
    fps: float,
) -> dict:
    return {
        "kind": "caltrans_hls",
        "district": district,
        "index": index,
        "stream_url": stream_url,
        "static_url": static_url,
        "resolution": f"{width}x{height}",
        "fps": fps,
        "fps_kind": "true_hls",
        "segment_seconds": 5,
        "proxy_required": False,
        "verified_live": True,
        "verified_at": "2026-12-08",
        "probe": {
            "method": "ffprobe playlist + segment",
            "width": width,
            "height": height,
            "fps": fps,
        },
    }


def caltrans_cluster(
    cluster_id: str,
    name: str,
    city: str,
    center: dict,
    corridor_m: int,
    description: str,
    rows: list[tuple],
    district: str,
    height_m: float,
) -> dict:
    cams = []
    for (
        cam_id,
        cam_name,
        lat,
        lon,
        direction,
        route,
        width,
        height,
        fps,
        stream_url,
        static_url,
    ) in rows:
        heading = DIRECTIONS.get(direction, 0)
        cams.append(
            make_camera(
                cam_id,
                cam_name,
                f"Caltrans District {district.upper()}",
                caltrans_source(district, cam_id.split("-")[-1], stream_url, static_url, width, height, fps),
                lat,
                lon,
                heading,
                55,
                height_m,
                width,
                height,
                -10,
                {
                    "tier": "vehicle_hd",
                    "route": route,
                    "notes": (
                        "Caltrans freeway gantry. Vehicles, not pedestrians. "
                        "Direction comes from the district's coarse compass field; the "
                        "flat-ground homography is pose-derived and unverified."
                    ),
                },
            )
        )
    return {
        "id": cluster_id,
        "name": name,
        "city": city,
        "country": "US",
        "center": center,
        "corridor_m": corridor_m,
        "camera_count": len(cams),
        "hd_camera_count": len(cams),
        "tiers": ["vehicle_hd"],
        "description": description,
        "cameras": cams,
    }


def build() -> dict:
    shinjuku = []
    for cid, name, op, vid, lat, lon, hdg, fov, h in SHINJUKU:
        shinjuku.append(
            make_camera(cid, name, op, yt_source(vid), lat, lon, hdg, fov, h, 1920, 1080, -14)
        )

    times_square = []
    for cid, name, op, vid, lat, lon, hdg, fov, h in TIMES_SQUARE_YT:
        fps = 60 if "60" in name else 30
        times_square.append(
            make_camera(
                cid, name, op, yt_source(vid, fps=fps), lat, lon, hdg, fov, h,
                1920, 1080, -16, {"tier": "identity_hd"},
            )
        )
    for i, (name, uuid, lat, lon, hdg) in enumerate(NYC_DOT, 1):
        cid = "ts-dot-" + uuid.split("-")[0]
        times_square.append(
            make_camera(
                cid, f"NYC DOT {name}", "NYC DOT", dot_source(uuid), lat, lon, hdg,
                52, 6.5, 352, 240, -12,
                {
                    "tier": "spatial_radar",
                    "notes": "352x240, 1 fps JPEG. Continuity/location layer, not face re-ID.",
                },
            )
        )

    shibuya = []
    for cid, name, op, vid, lat, lon, hdg, fov, h, counter in SHIBUYA:
        extra = {"tier": "identity_hd"}
        if counter:
            extra["counter_roi"] = {
                "normalized_xyxy": COUNTER_ROI,
                "operator": "Intelligence Design inc. / Shibuya Center Shopping Street",
                "pattern": r"Current number of pedestrians\s+(\d+)",
                "sample_text": "Current number of pedestrians 0 people (male: 0%, female: 0%)",
            }
        shibuya.append(
            make_camera(cid, name, op, yt_source(vid), lat, lon, hdg, fov, h, 1920, 1080, -12, extra)
        )

    caltrans_d12 = caltrans_cluster(
        "caltrans_d12_santa_ana",
        "Orange County / Santa Ana Freeways",
        "Santa Ana",
        {"lat": 33.7909, "lon": -117.8904},
        1900,
        "Seven live Caltrans D12 HLS cameras around the I-5 / SR-57 / SR-22 interchange arc. Vehicle tracking only; no pedestrians.",
        CALTRANS_D12,
        "d12",
        12.0,
    )
    caltrans_d11 = caltrans_cluster(
        "caltrans_d11_san_diego",
        "San Diego / Otay Mesa Freeways",
        "San Diego",
        {"lat": 32.5609, "lon": -116.9444},
        1750,
        "Nine live Caltrans D11 HLS cameras around the I-905 / SR-125 / SR-11 corridor near Otay Mesa. Vehicle tracking only; no pedestrians.",
        CALTRANS_D11,
        "d11",
        12.0,
    )

    return {
        "version": "1.1",
        "generated_at": "2026-12-08T15:00:00Z",
        "audit_source": FEED_REGISTRY,
        "legacy_audit_source": AUDIT,
        "coordinate_reference": "WGS84; FOV polygons and homographies are approximate until landmark-calibrated.",
        "schema": {
            "coordinates": "WGS84 longitude/latitude in decimal degrees",
            "pixel_pts": "[[x, y], ...] source-image pixels, clockwise from near-left",
            "gps_pts": "[[lon, lat], ...] ground points matching pixel_pts order",
            "camera_fov_polygon": "closed GeoJSON linear ring [[lon, lat], ...]",
            "homography": "3x3 perspective transform solved from pixel_pts -> gps_pts (local metre solve)",
            "pose": "camera height, pitch, heading, horizontal FOV and image size used for pose-derived calibration",
        },
        "proxy": {
            "env": "OVERLOOK_SOCKS_PROXY",
            "default": "socks5h://127.0.0.1:1081",
            "why": "YouTube rejects datacenter IPs with LOGIN_REQUIRED.",
        },
        "clusters": {
            "shinjuku": {
                "id": "shinjuku",
                "name": "Shinjuku Kabukicho",
                "city": "Tokyo",
                "country": "JP",
                "center": {"lat": 35.6940, "lon": 139.7009},
                "corridor_m": 572,
                "camera_count": len(shinjuku),
                "hd_camera_count": len(shinjuku),
                "tiers": ["identity_hd"],
                "description": "Eight 1080p30 street cams along the station -> O-guard -> Kabukicho walking corridor.",
                "cameras": shinjuku,
            },
            "times_square": {
                "id": "times_square",
                "name": "Times Square / Midtown",
                "city": "New York",
                "country": "US",
                "center": {"lat": 40.7580, "lon": -73.9855},
                "corridor_m": 300,
                "camera_count": len(times_square),
                "hd_camera_count": len(TIMES_SQUARE_YT),
                "tiers": ["spatial_radar", "identity_hd"],
                "description": "14 NYC DOT 1 fps radar cams in a 300 m, 4-block grid plus 4 HD YouTube identity anchors.",
                "cameras": times_square,
            },
            "shibuya": {
                "id": "shibuya",
                "name": "Shibuya Center-gai",
                "city": "Tokyo",
                "country": "JP",
                "center": {"lat": 35.6600, "lon": 139.6990},
                "corridor_m": 300,
                "camera_count": len(shibuya),
                "hd_camera_count": len(shibuya),
                "tiers": ["identity_hd"],
                "description": "Four 1080p30 cams down one shopping street, including the operator's burnt-in AI pedestrian counter.",
                "cameras": shibuya,
            },
            "caltrans_d12_santa_ana": caltrans_d12,
            "caltrans_d11_san_diego": caltrans_d11,
        },
        "search": {
            "default_cluster": "shinjuku",
            "examples": [
                "red jacket with backpack",
                "yellow cab",
                "person walking a bicycle",
                "white delivery truck",
                "someone in a black coat",
            ],
        },
    }


if __name__ == "__main__":
    out = ROOT / "config" / "clusters.json"
    out.write_text(json.dumps(build(), indent=2) + "\n")
    clusters = build()["clusters"]
    total = sum(c["camera_count"] for c in clusters.values())
    print(f"wrote {out} ({total} cameras across {len(clusters)} clusters)")
    for key, c in clusters.items():
        print(f"  {key:12s} {c['camera_count']:2d} cams  {c['hd_camera_count']} HD")
