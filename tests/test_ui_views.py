import os
import re

import pytest

os.environ["OVERLOOK_LIVE"] = "0"
from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402
from server.views import byo, camera_status, redact_url  # noqa: E402

STATUSES = {"live", "degraded", "archive", "offline"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c
    byo.clear()


def test_camera_status_rules():
    assert camera_status({"online": False, "live": True, "last_frame_age_s": 1}) == "offline"
    assert camera_status({"live": True, "last_frame_age_s": 4}) == "live"
    assert camera_status({"live": True, "last_frame_age_s": 400}) == "degraded"
    assert camera_status({"live": False, "feed_verified_live": True}) == "degraded"
    assert camera_status({"live": False, "frame_available": True}) == "archive"
    assert camera_status({"live": False}) == "offline"


def test_cameras_carry_honest_status(client):
    cams = client.get("/api/cameras").json()["cameras"]
    assert cams
    for cam in cams:
        assert cam["status"] in STATUSES
        assert cam["status_label"]
        # Live overlay is off in tests: nothing may claim to be live.
        assert cam["status"] != "live"


def test_cameras_query_and_limit_feed_the_palette(client):
    res = client.get("/api/cameras", params={"q": "Broadway @ 45", "limit": 5}).json()
    assert 1 <= res["count"] <= 5
    assert res["total"] >= res["count"]
    assert all("broadway @ 45" in cam["name"].lower() for cam in res["cameras"])

    empty = client.get("/api/cameras", params={"q": "no-such-camera-name"}).json()
    assert empty["count"] == 0 and empty["cameras"] == []
    # Default shape is unchanged for existing callers.
    full = client.get("/api/cameras").json()
    assert full["count"] == full["total"] == len(full["cameras"])


def test_overview_counts_match_cameras(client):
    data = client.get("/api/overview").json()
    assert data["live_overlay"] is False
    total = sum(data["status_counts"].values())
    assert total == len(client.get("/api/cameras").json()["cameras"])
    assert data["status_counts"]["live"] == 0
    for c in data["clusters"]:
        assert c["center"]["lat"] and c["center"]["lon"]
        assert sum(c["status_counts"].values()) == c["camera_count"]
        assert c["live_detections"] == 0
        assert c["anomalies"] == 0


def test_overview_reports_catalogue_total(client):
    """The pill advertises the merged catalogue; the served subset is separate."""
    from server.views import catalog_total

    data = client.get("/api/overview").json()
    served = sum(data["status_counts"].values())
    assert data["camera_total"] == served
    assert data["catalog_total"] == catalog_total() > 0
    assert data["catalog_total"] >= served


def test_camera_timeline(client):
    cam_id = next(t["camera_id"] for t in client.get("/api/tracks").json()["tracks"])
    data = client.get(f"/api/cameras/{cam_id}/timeline").json()
    assert data["camera_id"] == cam_id
    assert data["count"] >= 1
    times = [i["started_at"] for i in data["items"]]
    assert times == sorted(times, reverse=True)
    assert all(i["source"] == "archive" for i in data["items"])
    assert client.get("/api/cameras/nope/timeline").status_code == 404


def test_byo_rtsp_lifecycle(client):
    bad = client.post("/api/byo", json={"url": "http://example.com/x", "lat": 1, "lon": 2})
    assert bad.status_code == 400
    res = client.post(
        "/api/byo",
        json={"name": "Gate", "url": "rtsp://admin:secret@192.168.1.20:554/s1", "lat": 33.79, "lon": -117.89},
    )
    assert res.status_code == 200
    cam = res.json()
    assert cam["status"] == "pending" and cam["feed_verified_live"] is False
    assert "secret" not in cam["url"] and "admin" not in cam["url"]
    listed = client.get("/api/byo").json()
    assert any(c["id"] == cam["id"] for c in listed["cameras"])
    assert client.get("/api/overview").json()["byo_cameras"] >= 1
    assert client.delete(f"/api/byo/{cam['id']}").status_code == 200
    assert client.delete(f"/api/byo/{cam['id']}").status_code == 404


def test_overview_counts_every_camera_once(client):
    """Overview tallies must match the per-camera public status exactly."""
    from server.state import state as _state
    from server.views import camera_status as _status, overview as _overview

    data = _overview(_state)
    expected: dict[str, dict[str, int]] = {}
    for cam in _state.cameras.values():
        status = _status(_state.camera_public(cam))
        row = expected.setdefault(
            cam["cluster"], {"live": 0, "degraded": 0, "archive": 0, "offline": 0}
        )
        row[status] += 1
    for row in data["clusters"]:
        assert row["camera_count"] == sum(expected.get(row["id"], {}).values()), row["id"]
        assert row["status_counts"] == expected.get(
            row["id"], {"live": 0, "degraded": 0, "archive": 0, "offline": 0}
        ), row["id"]
    assert data["status_counts"] == {
        key: sum(row.get(key, 0) for row in expected.values())
        for key in ("live", "degraded", "archive", "offline")
    }
    assert sum(data["status_counts"].values()) == len(_state.cameras)
    assert data["camera_total"] == len(_state.cameras)


def test_redact_url():
    assert redact_url("rtsp://u:p@host:554/a?b=1") == "rtsp://***@host:554/a?b=1"
    assert redact_url("rtsp://host/a") == "rtsp://host/a"


def test_index_template_contract(client):
    html = client.get("/").text
    for el_id in [
        "map", "search-form", "search-input", "palette", "btn-world", "btn-radar",
        "btn-tripwires", "btn-offline", "status-pill",
        "status-cams", "status-tripwires", "right-card", "tpl-camera", "feed-img",
        "feed-canvas", "feed-overlay", "feed-expand", "feed-source-link",
        "act-detect", "act-track", "act-tripwire", "act-cli", "cam-details",
        "pane-info", "pane-history", "history-time", "history-rules", "history-pulse",
        "rules-drawer", "rules-list", "alert-events", "rule-form-slot",
    ]:
        assert f'id="{el_id}"' in html, el_id
    # One unified command search; the live count is filled from /api/overview.
    assert 'placeholder="Search cameras, cities, or actions..."' in html
    assert "19,552" not in html  # no advertised count that the API cannot serve
    # The permanent sidebar, breadcrumb dropdowns, filter pill bar and status bar are gone.
    for gone in ("left-card", "filterbar", "crumbs", "statusbar", "class-seg", "window-seg", "mode-seg", "scope-seg", "btn-anomaly", "btn-rules", "show-offline"):
        assert f'id="{gone}"' not in html, gone
    # Details must start collapsed, with no tab walls in the camera card.
    assert 'class="details" id="cam-details"' in html
    assert "open" not in re.search(r'<details[^>]*>', html).group(0)
    assert re.search(r"maplibre-gl@\d+\.\d+\.\d+/", html)
    for name in ["app.js", "map.js", "viewer.js", "ui.js", "api.js", "ws.js", "alerts.js"]:
        assert client.get(f"/js/{name}").status_code == 200
    assert client.get("/css/app.css").status_code == 200


def test_css_is_full_bleed_and_minimal():
    css = open(os.path.join(os.path.dirname(__file__), "..", "web", "css", "app.css")).read()
    assert "#map { position: fixed; inset: 0;" in css
    assert ".statusbar" not in css and ".filterbar" not in css and ".left {" not in css


def test_web_has_no_fog_or_fake_hud():
    root = os.path.join(os.path.dirname(__file__), "..", "web")
    js = open(os.path.join(root, "js", "map.js")).read()
    assert "setFog" not in js and "setSky" not in js
    html = open(os.path.join(root, "index.html")).read()
    assert "grain" not in html and "vignette" not in html and "feed-scan" not in html
