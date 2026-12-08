import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from ingest import caltrans

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config" / "clusters.json").read_text())

ENTRIES = [
    {
        "cctv": {
            "index": "101",
            "recordTimestamp": {"recordEpoch": "1760000000"},
            "location": {
                "locationName": "I-5 : (1) Test North",
                "longitude": "-117.9000",
                "latitude": "33.7500",
                "direction": "North",
                "route": "I-5",
                "county": "Orange",
                "nearbyPlace": "Anaheim",
                "elevation": "20",
            },
            "inService": "true",
            "imageData": {
                "streamingVideoURL": "https://wzmedia.dot.ca.gov/D12/test.stream/playlist.m3u8",
                "static": {
                    "currentImageURL": "/data/d12/cctv/image/test/test.jpg",
                    "currentImageUpdateFrequency": "5",
                },
            },
        }
    },
    {
        "cctv": {
            "index": "102",
            "location": {
                "locationName": "SR-57 : (2) Test South",
                "longitude": "-117.8000",
                "latitude": "33.8000",
                "direction": "South",
                "route": "SR-57",
            },
            "imageData": {"streamingVideoURL": None},
        }
    },
    {"cctv": {"index": "103", "location": {"locationName": "no coordinates"}, "imageData": {}}},
]


def test_district_url_validation():
    assert caltrans.district_json_url("d12").endswith("/data/d12/cctv/cctvStatusD12.json")
    with pytest.raises(ValueError):
        caltrans.district_json_url("d99")
    with pytest.raises(ValueError):
        caltrans.district_json_url("../../etc")


def test_normalize_flattens_and_absolutises_static_url():
    cam = caltrans.normalize(ENTRIES[0], district="D12")
    assert cam["district"] == "d12"
    assert cam["index"] == "101"
    assert cam["lat"] == 33.75 and cam["lon"] == -117.9
    assert cam["static_url"].startswith("https://cwwp2.dot.ca.gov/data/d12/")
    assert cam["stream_url"].endswith(".m3u8")
    assert cam["in_service"] is True
    assert caltrans.normalize(ENTRIES[2], district="d12") is None


def test_cameras_near_filters_radius_and_sorts():
    cams = caltrans.cameras_near("d12", 33.7505, -117.9005, 100, ENTRIES)
    assert [c["index"] for c in cams] == ["101"]
    assert cams[0]["distance_m"] < 100
    assert caltrans.cameras_near("d12", 33.76, -117.91, 1, ENTRIES) == []


def test_probe_hls_parses_ffprobe_json(monkeypatch):
    payload = (
        '{"streams":[{"width":1280,"height":720,"r_frame_rate":"30/1","codec_name":"h264"}]}'
    )
    monkeypatch.setattr(
        caltrans, "run_command", lambda cmd, timeout=0: CompletedProcess(cmd, 0, payload, "")
    )
    probe = caltrans.probe_hls("https://example.test/live.m3u8")
    assert probe["ok"] is True
    assert probe["width"] == 1280 and probe["height"] == 720
    assert probe["fps"] == 30.0
    assert probe["codec"] == "h264"


def test_probe_hls_reports_dead_playlist(monkeypatch):
    monkeypatch.setattr(
        caltrans,
        "run_command",
        lambda cmd, timeout=0: CompletedProcess(cmd, 1, "", "Server returned 404 Not Found"),
    )
    probe = caltrans.probe_hls("https://example.test/dead.m3u8")
    assert probe["ok"] is False
    assert "404" in probe["error"]


def test_caltrans_stream_never_uses_the_youtube_proxy():
    flat = caltrans.normalize(ENTRIES[0], district="d12")
    cam = {"id": "test-cam", "source": flat}
    stream = caltrans.CaltransHLSStream(cam)
    try:
        assert stream.proxy is None
        assert stream.status.kind == "caltrans_hls"
        assert stream.manifest() == flat["stream_url"]
    finally:
        stream.close()


def test_registry_caltrans_cameras_are_verified_and_local():
    clusters = CONFIG["clusters"]
    assert clusters["caltrans_d12_santa_ana"]["camera_count"] == 7
    assert clusters["caltrans_d11_san_diego"]["camera_count"] == 9
    for cluster in (clusters["caltrans_d12_santa_ana"], clusters["caltrans_d11_san_diego"]):
        for cam in cluster["cameras"]:
            src = cam["source"]
            assert src["kind"] == "caltrans_hls"
            assert src["verified_live"] is True
            assert src["proxy_required"] is False
            assert src["stream_url"].startswith("https://wzmedia.dot.ca.gov/")
            assert src["static_url"].startswith("https://cwwp2.dot.ca.gov/")
            assert src["probe"]["fps"] >= 15
            assert cam["tier"] == "vehicle_hd"
            assert cam["homography"]["verified"] is False
            distance = caltrans._haversine_m(
                cluster["center"]["lat"], cluster["center"]["lon"], cam["lat"], cam["lon"]
            )
            assert distance <= cluster["corridor_m"]
