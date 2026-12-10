import io
import os

import httpx
import pytest
from PIL import Image

os.environ["OVERLOOK_LIVE"] = "0"
os.environ["OVERLOOK_GLOBAL_CATALOG"] = "0"
os.environ["OVERLOOK_SNAPSHOT_FETCH"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from ingest.global_cameras import (  # noqa: E402
    build_catalog,
    fetch_snapshot,
    ground_polygon,
    parse_finland,
    parse_hong_kong,
    parse_sydney,
    snapshot_url,
    source_link_for,
)
from server.app import app  # noqa: E402
from server.state import state  # noqa: E402
from server.views import camera_status  # noqa: E402


def _jpeg_bytes(size=(320, 240)) -> bytes:
    import random

    rng = random.Random(7)
    img = Image.frombytes("RGB", size, rng.randbytes(size[0] * size[1] * 3))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


FI_PAYLOAD = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "C04507",
            "geometry": {"type": "Point", "coordinates": [23.7695, 61.4627, 0.0]},
            "properties": {
                "id": "C04507",
                "name": "vt3_Tampere_Lakalaiva",
                "presets": [{"id": "C0450701", "inCollection": True}, {"id": "C0450702", "inCollection": True}],
            },
        },
        {
            "id": "C01513",
            "geometry": {"type": "Point", "coordinates": [24.9484, 60.2444, 0.0]},
            "properties": {
                "id": "C01513",
                "name": "st101_Helsinki_Pakila",
                "presets": [{"id": "C0151301", "inCollection": True}],
            },
        },
        {  # no presets -> skipped
            "id": "C99999",
            "geometry": {"type": "Point", "coordinates": [24.0, 60.0]},
            "properties": {"id": "C99999", "name": "empty", "presets": []},
        },
    ],
}

HK_XML = """<?xml version="1.0" encoding="UTF-8"?>
<image-list>
  <image>
    <key>H429F</key><region>Hong Kong Island</region><district>Southern</district>
    <description>Aberdeen Praya Road near Fish Market [H429F]</description>
    <latitude>22.24845</latitude><longitude>114.1505</longitude>
    <url>https://tdcctv.data.one.gov.hk/H429F.JPG</url>
  </image>
  <image>
    <key>BAD</key><description>Missing coords [BAD]</description>
    <url>https://tdcctv.data.one.gov.hk/BAD.JPG</url>
  </image>
</image-list>
"""

NSW_PAYLOAD = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "x1",
            "geometry": {"type": "Point", "coordinates": [151.188029, -33.86789]},
            "properties": {
                "region": "SYD_MET",
                "title": "Anzac Bridge (Eastbound)",
                "view": "Looking east towards the Sydney CBD.",
                "direction": "E",
                "href": "https://webcams.transport.nsw.gov.au/livetraffic-webcams/cameras/anzac_bridge_eastbound.jpeg",
            },
        }
    ],
}


def test_parse_finland_assigns_nearest_city_first_preset_only():
    cams = parse_finland(FI_PAYLOAD)
    assert [c["id"] for c in cams] == ["fi-C0450701", "fi-C0151301"]
    assert cams[0]["cluster"] == "finland_tampere"
    assert cams[1]["cluster"] == "finland_helsinki"
    assert cams[0]["source"]["kind"] == "digitraffic_jpeg"
    assert cams[0]["source"]["image_url"] == "https://weathercam.digitraffic.fi/C0450701.jpg"
    assert cams[0]["source"]["verified_live"] is True
    assert cams[0]["source"]["snapshot_only"] is True
    assert cams[0]["operator"] == "Fintraffic Finland"
    for cam in cams:
        ring = cam["camera_fov_polygon"]
        assert ring[0] == ring[-1] and len(ring) >= 5


def test_parse_hong_kong_xml():
    cams = parse_hong_kong(HK_XML)
    assert len(cams) == 1  # the coordinate-less entry is skipped
    cam = cams[0]
    assert cam["id"] == "hk-H429F"
    assert cam["cluster"] == "hong_kong"
    assert cam["name"] == "Aberdeen Praya Road near Fish Market"
    assert cam["source"]["kind"] == "hk_td_jpeg"
    assert cam["source"]["image_url"] == "https://tdcctv.data.one.gov.hk/H429F.JPG"
    assert cam["lat"] == 22.24845 and cam["lon"] == 114.1505


def test_parse_sydney_geojson():
    cams = parse_sydney(NSW_PAYLOAD)
    assert len(cams) == 1
    cam = cams[0]
    assert cam["id"] == "nsw-anzac_bridge_eastbound"
    assert cam["cluster"] == "sydney"
    assert cam["heading_deg"] == 90
    assert cam["source"]["kind"] == "nsw_jpeg"
    assert source_link_for(cam["source"], cam) == (
        "TfNSW Sydney",
        "https://www.livetraffic.com/traffic-cameras",
    )


def test_build_catalog_clusters_and_counts():
    catalog = build_catalog(FI_PAYLOAD, HK_XML, NSW_PAYLOAD, fetched_at=123.0)
    by_id = {c["id"]: c for c in catalog["clusters"]}
    assert by_id["finland_tampere"]["camera_count"] == 1
    assert by_id["finland_helsinki"]["camera_count"] == 1
    assert by_id["hong_kong"]["camera_count"] == 1
    assert by_id["sydney"]["camera_count"] == 1
    assert by_id["hong_kong"]["country"] == "HK"
    assert by_id["sydney"]["country"] == "AU"
    assert len(catalog["cameras"]) == 4


def test_ground_polygon_cone_and_disc():
    cone = ground_polygon(60.17, 24.94, 90.0)
    assert cone[0] == [24.94, 60.17] and cone[0] == cone[-1]
    disc = ground_polygon(60.17, 24.94, None)
    assert disc[0] == disc[-1] and len(disc) == 7


def test_snapshot_url_and_source_links():
    assert snapshot_url({"kind": "nyc_dot_jpeg", "image_url": "https://x/y.jpg"}) == "https://x/y.jpg"
    assert snapshot_url({"kind": "caltrans_hls", "static_url": "https://x/s.jpg", "stream_url": "https://x/p.m3u8"}) == "https://x/s.jpg"
    assert snapshot_url({"kind": "youtube_hls", "watch_url": "https://www.youtube.com/watch?v=abc"}) is None
    assert source_link_for({"kind": "nyc_dot_jpeg"}, {})[0] == "NYC DOT"
    label, url = source_link_for({"kind": "caltrans_hls", "district": "d11"}, {})
    assert label == "Caltrans D11" and "cctvStatusD11" in url
    label, url = source_link_for({"kind": "youtube_hls", "watch_url": "https://www.youtube.com/watch?v=abc"}, {})
    assert label == "YouTube Live" and url.startswith("https://www.youtube.com/")


def test_fetch_snapshot_validates_jpeg():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_jpeg_bytes(), headers={"content-type": "image/jpeg"})

    data = fetch_snapshot({"kind": "digitraffic_jpeg", "image_url": "https://example.test/c.jpg"},
                           transport=httpx.MockTransport(handler))
    assert data.startswith(b"\xff\xd8")

    def bad(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>nope</html>", headers={"content-type": "text/html"})

    with pytest.raises(RuntimeError):
        fetch_snapshot({"kind": "hk_td_jpeg", "image_url": "https://example.test/c.jpg"},
                       transport=httpx.MockTransport(bad))
    with pytest.raises(RuntimeError):
        fetch_snapshot({"kind": "youtube_hls"})


def test_snapshot_status_rules():
    # Snapshot-only catalogue camera with a fresh catalogue: live feed.
    assert camera_status({
        "online": True, "live": False, "snapshot_only": True,
        "snapshot_feed_live": True, "feed_verified_live": True,
    }) == "live"
    # Same camera, catalogue stale/off: verified feed, no frame held yet.
    assert camera_status({
        "online": True, "live": False, "snapshot_only": True,
        "snapshot_feed_live": False, "feed_verified_live": True,
    }) == "degraded"
    # A held snapshot inside its (longer) cadence window still counts live.
    assert camera_status({
        "online": True, "live": True, "last_frame_age_s": 400,
        "live_fresh_window_s": 600,
    }) == "live"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_global_catalog_disabled_in_tests(client):
    health = client.get("/api/health").json()
    assert health["global_catalog"]["enabled"] is False
    assert health["global_catalog"]["cameras"] == 0
    assert health["cameras"] == 46


def test_every_camera_carries_source_link(client):
    cams = client.get("/api/cameras").json()["cameras"]
    for cam in cams:
        assert cam["source_label"], cam["id"]
        assert cam["source_url"].startswith("http"), cam["id"]
        assert "last_available_at" in cam
    by_kind = {}
    for cam in cams:
        by_kind.setdefault(cam["source_kind"], cam)
    assert by_kind["nyc_dot_jpeg"]["source_label"] == "NYC DOT"
    assert by_kind["caltrans_hls"]["source_label"].startswith("Caltrans")
    assert by_kind["youtube_hls"]["source_label"] == "YouTube Live"


def test_on_demand_snapshot_frame_for_caltrans_without_sample(client, monkeypatch):
    """ca-174 has no sample files: its live static JPEG must be fetched on demand."""
    calls = []

    def fake_fetch(source, timeout=12.0, transport=None):
        calls.append(source.get("kind"))
        return _jpeg_bytes()

    monkeypatch.setattr(state, "_snapshot_fetch_enabled", lambda: True)
    monkeypatch.setattr("server.state.fetch_snapshot", fake_fetch)
    # Clear any cache entry from earlier runs in this process.
    with state._snap_lock:
        state._snap_cache.pop("ca-174", None)
        state._snap_failures.pop("ca-174", None)

    res = client.get("/api/cameras/ca-174/frame")
    assert res.status_code == 200, res.text
    assert res.content.startswith(b"\xff\xd8")
    assert res.headers["x-frame-source"] == "snapshot"
    assert res.headers["x-feed-state"] == "LIVE"
    assert calls == ["caltrans_hls"]

    cam = client.get("/api/cameras/ca-174").json()
    assert cam["last_available_at"] is not None
    assert cam["frame_available"] is True

    # Second hit serves the cache (no extra upstream fetch within the interval).
    res2 = client.get("/api/cameras/ca-174/frame")
    assert res2.status_code == 200
    assert calls == ["caltrans_hls"]

    # Do not leak a "live" held snapshot into later test modules.
    with state._snap_lock:
        state._snap_cache.pop("ca-174", None)
    state.cameras["ca-174"]["last_snapshot_at"] = None


def test_snapshot_fetch_failure_falls_back_to_sample(client, monkeypatch):
    def boom(source, timeout=12.0, transport=None):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(state, "_snapshot_fetch_enabled", lambda: True)
    monkeypatch.setattr("server.state.fetch_snapshot", boom)
    with state._snap_lock:
        state._snap_cache.pop("ca-423", None)
        state._snap_failures.pop("ca-423", None)

    res = client.get("/api/cameras/ca-423/frame")
    assert res.status_code == 200  # archived sample, honestly badged
    assert res.headers["x-frame-source"] in ("sample", "still")
    cam = client.get("/api/cameras/ca-423").json()
    assert cam["last_available_at"] is not None  # sample mtime


def test_youtube_camera_without_sample_is_honest_404(client):
    assert client.get("/api/cameras/ts-youtube-north/frame").status_code == 404
    cam = client.get("/api/cameras/ts-youtube-north").json()
    assert cam["last_available_at"] is None  # UI shows "never fetched yet"


def test_ui_declutter_and_controls(client):
    html = client.get("/").text
    assert 'id="conn-dot"' not in html
    assert 'id="conn-label"' not in html
    # Minimal UI: one floating card with a collapsed details drawer, no tab walls.
    assert 'data-tab=' not in html
    assert 'id="cam-details"' in html
    for action in ("act-detect", "act-track", "act-tripwire", "act-cli"):
        assert f'id="{action}"' in html
    app_js = client.get("/js/app.js").text
    assert "crumb-select" not in app_js
    assert "paletteMatches" in app_js
    assert "Last available" in app_js
    assert "Larger view" in html
    assert "feed-expanded" in app_js


def test_buildings_are_crisp_3d_in_map_js():
    js = open(os.path.join(os.path.dirname(__file__), "..", "web", "js", "map.js")).read()
    assert '"fill-extrusion-height"' in js
    assert "render_height" in js
    assert "minzoom: 14" in js
    assert "#22344a" in js  # height-ramped colour restored from before 4b02acf
