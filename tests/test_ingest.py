import json
from pathlib import Path

import cv2

from ingest.youtube_hls import parse_manifest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config" / "clusters.json").read_text())

REQUIRED_SAMPLES = [
    "shinjuku-kabukicho-2",
    "shinjuku-oguard",
    "ts-dot-053e8995",
    "ts-dot-1927b469",
    "shibuya-center-gai-arch",
]


def test_parse_manifest_absolute_and_relative_urls():
    text = "\n".join(
        [
            "#EXTM3U",
            "#EXT-X-TARGETDURATION:5",
            "#EXT-X-MEDIA-SEQUENCE:5017949",
            "#EXTINF:5.0,",
            "https://example.com/seg1.ts",
            "#EXTINF:5.0,",
            "seg2.ts",
        ]
    )
    seq, duration, segments = parse_manifest(text, "https://example.com/live/index.m3u8")
    assert seq == 5017949
    assert duration == 5.0
    assert segments == ["https://example.com/seg1.ts", "https://example.com/live/seg2.ts"]


def test_verified_sample_metadata_matches_registry():
    for cam_id in REQUIRED_SAMPLES:
        meta_path = ROOT / "data" / "samples" / cam_id / "meta.json"
        assert meta_path.exists(), f"missing live sample for {cam_id}"
        meta = json.loads(meta_path.read_text())
        assert meta["verified_live"] is True
        assert meta["camera_id"] == cam_id
        assert len(meta.get("frames", [])) >= 1
        img = cv2.imread(str(meta_path.parent / meta["frames"][0]["file"]))
        assert img is not None
        assert img.shape[1] >= 352


def test_registry_youtube_sources_are_proxy_bound():
    for cluster in CONFIG["clusters"].values():
        for cam in cluster["cameras"]:
            src = cam["source"]
            if src["kind"] == "youtube_hls":
                assert src["proxy_required"] is True
                assert src["video_id"]
                assert "watch?v=" in src["watch_url"]
            elif src["kind"] == "nyc_dot_jpeg":
                assert src["proxy_required"] is False
                assert src["image_url"].startswith("https://webcams.nyctmc.org/api/cameras/")
            elif src["kind"] == "caltrans_hls":
                assert src["proxy_required"] is False
                assert src["stream_url"].startswith("https://wzmedia.dot.ca.gov/")
                assert src["verified_live"] is True
                assert src["probe"]["width"] > 0
            else:
                raise AssertionError(f"unexpected source kind {src['kind']}")


def test_nyc_dot_inventory_count_in_registry():
    dot = [
        cam
        for cluster in CONFIG["clusters"].values()
        for cam in cluster["cameras"]
        if cam["source"]["kind"] == "nyc_dot_jpeg"
    ]
    assert len(dot) == 14
    assert len({cam["source"]["uuid"] for cam in dot}) == 14
