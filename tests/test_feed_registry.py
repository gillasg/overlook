import json
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config" / "clusters.json").read_text())
REGISTRY = ROOT / "docs" / "feed-registry.md"

ALLOWED_HOSTS = {
    "youtube_hls": {"www.youtube.com"},
    "nyc_dot_jpeg": {"webcams.nyctmc.org"},
    "caltrans_hls": {"wzmedia.dot.ca.gov", "cwwp2.dot.ca.gov"},
}


def cameras():
    for name, cluster in CONFIG["clusters"].items():
        for cam in cluster["cameras"]:
            yield name, cam


def test_every_camera_has_honest_provenance_and_geometry():
    for cluster_name, cam in cameras():
        src = cam["source"]
        assert src["kind"] in ALLOWED_HOSTS, (cam["id"], src["kind"])
        assert src["verified_live"] is True, cam["id"]
        assert isinstance(src["proxy_required"], bool)
        if src["kind"] == "youtube_hls":
            assert src["proxy_required"] is True
            assert urlparse(src["watch_url"]).netloc in ALLOWED_HOSTS[src["kind"]]
        else:
            assert src["proxy_required"] is False
        host = urlparse(src.get("stream_url") or src.get("image_url") or "").netloc
        if src["kind"] == "caltrans_hls":
            assert host in ALLOWED_HOSTS[src["kind"]]
            assert urlparse(src["static_url"]).netloc == "cwwp2.dot.ca.gov"
        if src["kind"] == "nyc_dot_jpeg":
            assert host in ALLOWED_HOSTS[src["kind"]]

        assert cam["homography"]["method"] in ("pose-derived", "landmark")
        assert cam["homography"]["verified"] is False or cam["homography"]["method"] == "landmark"
        assert cam["calibration"]["verified"] is False
        assert -90 <= cam["lat"] <= 90 and -180 <= cam["lon"] <= 180
        assert cam["fov_deg"] > 0 and cam["heading_deg"] >= 0


def test_camera_and_source_ids_are_unique():
    ids = [cam["id"] for _, cam in cameras()]
    assert len(ids) == len(set(ids))
    sources = [
        cam["source"].get("video_id") or cam["source"].get("uuid") or cam["source"].get("stream_url")
        for _, cam in cameras()
    ]
    assert all(sources)
    assert len(sources) == len(set(sources))


def test_cluster_metadata_matches_camera_lists():
    for name, cluster in CONFIG["clusters"].items():
        assert cluster["id"] == name
        assert cluster["camera_count"] == len(cluster["cameras"])
        assert cluster["hd_camera_count"] <= cluster["camera_count"]
        assert cluster["center"]["lat"] and cluster["center"]["lon"]
        assert cluster["description"]


def test_feed_registry_documents_accepted_and_rejected_sources():
    text = REGISTRY.read_text()
    for cluster_id in CONFIG["clusters"]:
        assert cluster_id in text, f"{cluster_id} missing from docs/feed-registry.md"
    for rejected in ("TfL", "Windy", "Singapore", "TripCheck", "Taiwan MOTC"):
        assert rejected in text
    assert "residential" in text.lower()
    assert "2026-12-08" in text


def test_no_unverified_placeholder_cameras():
    # Every camera must carry either a probe block, a UUID or a YouTube id.
    for _, cam in cameras():
        src = cam["source"]
        assert any(
            key in src for key in ("video_id", "uuid", "stream_url", "image_url")
        ), cam["id"]
        assert src.get("verified_live") is True
