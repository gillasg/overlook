"""Indoor Security console: fixture shape, loader preference, UI contracts.

Author: Angad Gill
"""

from __future__ import annotations

import json
from pathlib import Path

from server.indoor import load_indoor_payload

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_bundled_synthetic_fixture_shape():
    payload = json.loads(_read(WEB / "indoor-demo.json"))
    assert payload["synthetic"] is True
    assert "Synthetic" in payload["label"]
    assert payload["floor"]["width_m"] > 0 and payload["floor"]["height_m"] > 0
    assert len(payload["cameras"]) >= 4
    for cam in payload["cameras"]:
        assert {"id", "name", "x", "y", "fov_deg", "heading_deg"} <= set(cam)
    zones = {z["id"]: z for z in payload["zones"]}
    assert zones
    for zone in payload["zones"]:
        assert len(zone["polygon"]) >= 3
        assert isinstance(zone["measured"], bool)
    unmeasured = [z for z in payload["zones"] if not z["measured"]]
    assert unmeasured, "fixture must include explicit Not measured zones"
    for zone in unmeasured:
        series = payload["headcounts"][zone["id"]]
        assert series and all(p["count"] is None for p in series), "blind zones are never zero"
    assert payload["detections"]
    assert all({"track_id", "camera_id", "t", "x", "y"} <= set(d) for d in payload["detections"])
    assert payload["reid"]["candidates"]
    assert any(c["decision"] == "abstained" for c in payload["reid"]["candidates"])
    assert payload["opsReport15m"]["zones"]


def test_replay_artifact_preferred_over_bundled_fallback(tmp_path):
    data_dir = tmp_path / "indoor_demo"
    data_dir.mkdir()
    real = {"cameras": [{"id": "real-1"}], "zones": [], "source_marker": "artifact"}
    (data_dir / "indoor.json").write_text(json.dumps(real), encoding="utf-8")
    fallback = tmp_path / "fallback.json"
    fallback.write_text(json.dumps({"cameras": [{"id": "fake-1"}]}), encoding="utf-8")
    payload = load_indoor_payload(data_dir / "indoor.json", fallback)
    assert payload["source_marker"] == "artifact"

    payload = load_indoor_payload(tmp_path / "missing.json", fallback)
    assert payload["cameras"][0]["id"] == "fake-1"


def test_indoor_console_markup_contracts():
    html = _read(WEB / "index.html")
    for element_id in (
        "mode-ops",
        "mode-security",
        "indoor-panel",
        "indoor-zone-list",
        "indoor-cam-live",
        "indoor-view-plan",
        "indoor-view-wall",
        "indoor-plan",
        "indoor-wall",
        "indoor-play",
        "indoor-reset",
        "indoor-scrub",
        "indoor-headcount",
        "indoor-zone-stats",
        "indoor-blind-list",
        "indoor-search-input",
        "indoor-chips",
        "indoor-reid",
        "indoor-report-btn",
        "indoor-report",
    ):
        assert f'id="{element_id}"' in html, element_id
    assert ">Operations<" in html and ">Security<" in html
    assert "Floor Plan (m)" in html and "Live Wall" in html
    assert "15-minute ops report" in html
    # Outdoor console stays the default Operations mode.
    assert 'id="map"' in html and 'id="btn-world"' in html


def test_indoor_ui_copy_keeps_honest_semantics():
    css = _read(WEB / "css" / "indoor.css")
    assert "#0d1014" in css.lower()
    js = _read(WEB / "js" / "indoor.js")
    assert "Not measured" in js
    assert "ABSTAINED" in js
    assert "no face" in js.lower()
    adapter = _read(WEB / "js" / "indoor_adapter.js")
    assert "never" in adapter.lower() and "null" in adapter
    app_py = _read(ROOT / "server" / "app.py")
    assert '"/api/indoor"' in app_py
