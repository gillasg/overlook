"""Web UI contracts: no add-camera control, standalone view buttons, cluster fit.

The browser modules are vanilla JS with no build step, so the behavioural unit
tests live in ``tests/js`` and run through Node's built-in test runner. These
Python tests hold the markup and wiring contracts and then execute that JS
suite as part of the normal pytest run.
"""

from __future__ import annotations

import glob
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _header(html: str) -> str:
    return html.split("<header", 1)[1].split("</header>", 1)[0]


def _search_form(html: str) -> str:
    return re.search(r'<form class="search".*?</form>', html, re.S).group(0)


def test_no_add_camera_control_anywhere():
    html = _read(WEB / "index.html")
    js = _read(WEB / "js" / "app.js")
    for gone in ("+ Camera", "btn-add-cam", "byo-modal", "byo-name", "byo-form", "Add camera"):
        assert gone not in html, gone
    for gone in ("btn-add-cam", "openByo", "closeByo", "renderByoList", "api.byoAdd", "Add camera"):
        assert gone not in js, gone


def test_world_view_button_sits_right_of_logo_and_is_wired():
    html = _read(WEB / "index.html")
    header = _header(html)
    brand_at = header.index('class="brand"')
    world_at = header.index('id="btn-world"')
    search_at = header.index('id="search-form"')
    assert brand_at < world_at < search_at, "World View must be directly right of the logo"
    assert ">World View<" in header

    js = _read(WEB / "js" / "app.js")
    assert re.search(r'\$\("btn-world"\)\.addEventListener\("click", openWorld\)', js)


def test_every_top_bar_view_action_is_a_standalone_button():
    header = _header(_read(WEB / "index.html"))
    for button_id, handler in (
        ("btn-radar", "toggleRadar"),
        ("btn-tripwires", "openDrawer"),
        ("btn-offline", "toggleOffline"),
    ):
        assert f'id="{button_id}"' in header, button_id
        assert f'class="btn btn-view" id="{button_id}"' in header, button_id
    js = _read(WEB / "js" / "app.js")
    for button_id, handler in (
        ("btn-radar", "toggleRadar"),
        ("btn-tripwires", "openDrawer"),
        ("btn-offline", "toggleOffline"),
    ):
        assert re.search(rf'\$\("{button_id}"\)\.addEventListener\("click", {handler}\)', js)
    # Nothing is stuffed into the search field: no buttons and no view controls.
    form = _search_form(_read(WEB / "index.html"))
    assert "<button" not in form
    assert "btn-world" not in form and "btn-radar" not in form
    assert "PALETTE_ACTIONS" not in js


def test_cluster_select_fits_bbox_and_camera_click_stays_distinct():
    app_js = _read(WEB / "js" / "app.js")
    map_js = _read(WEB / "js" / "map.js")
    assert "radar.fitCluster(state.cameras" in app_js
    assert "loadRemainingCameras" in app_js and "radar.fitCluster(state.cameras)" in app_js
    assert "fitCluster(cameras" in map_js and "fitBounds(" in map_js
    # Cluster select and camera select remain two separate map affordances.
    assert 'click("ov-cluster"' in map_js and "onClusterClick" in map_js
    assert 'click("ov-camera"' in map_js and "onCameraClick" in map_js


def test_tripwires_panel_is_plain_english():
    html = _read(WEB / "index.html")
    assert "<h3>Rules</h3>" not in html
    assert "Event log" not in html
    assert "Recent alerts" in html
    js = _read(WEB / "js" / "app.js")
    assert "deleteRuleOptimistic" in js


def test_web_logic_suite():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed; JS unit tests cannot run")
    files = sorted(glob.glob(str(ROOT / "tests" / "js" / "*.test.mjs")))
    assert files, "no JS test files found"
    proc = subprocess.run(
        [node, "--test", *files],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "fail 0" in proc.stdout, proc.stdout
