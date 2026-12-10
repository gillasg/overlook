#!/usr/bin/env python3
"""Headless QA for the minimalist Overlook UI (full-bleed map + one floating card).

    .venv/bin/python tests/ui_minimal_qa.py --url http://127.0.0.1:8085

Checks the razor-thin top bar, the unified command search, the served-camera
status pill, the collapsed Details drawer and the four camera actions, and
writes screenshots plus a JSON report into reports/ui-minimal-qa/.

Fails on page errors, JavaScript console errors, or any failed UI assertion.
Resource-load noise (a missing tile/font/frame) is counted separately and does
not fail the run.
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright


def _served_count(url: str) -> int:
    with urllib.request.urlopen(f"{url}/api/overview", timeout=20) as res:
        data = json.loads(res.read().decode("utf-8"))
    total = int(data.get("camera_total") or 0)
    if total <= 0:
        raise SystemExit("overview reports no served cameras; is the service up?")
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8085")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "reports" / "ui-minimal-qa"))
    args = ap.parse_args()

    served = _served_count(args.url)
    served_label = f"{served:,} cams"
    placeholder_expected = f"Search {served:,} cameras, cities, or actions..."

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    page_errors: list[str] = []
    console_errors: list[str] = []
    resource_errors: list[str] = []
    checks: dict[str, object] = {}
    failed: list[str] = []

    def check(name: str, ok: bool, detail: object = None) -> None:
        checks[name] = {"ok": bool(ok), "detail": detail}
        if not ok:
            failed.append(name)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--enable-unsafe-swiftshader", "--use-gl=swiftshader", "--disable-dev-shm-usage"],
        )
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page.set_default_timeout(60000)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.on(
            "console",
            lambda msg: (
                resource_errors.append(msg.text)
                if msg.type == "error" and "Failed to load resource" in msg.text
                else console_errors.append(f"console.{msg.type}: {msg.text}")
                if msg.type == "error"
                else None
            ),
        )

        page.goto(args.url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector("#map canvas", timeout=45000)
        page.wait_for_function("document.body.dataset.ready === '1'", timeout=45000)
        page.wait_for_function(
            "document.getElementById('status-cams').textContent.trim() !== '—'",
            timeout=45000,
        )
        page.wait_for_timeout(1200)
        page.screenshot(path=str(out / "01-world.png"))

        # --- shell: full-bleed map, razor-thin bar, no sidebar / filter wall ---
        removed = page.evaluate(
            "() => ['left-card','filterbar','crumbs','statusbar','class-seg','scope-seg'].map(id => !!document.getElementById(id))"
        )
        check("sidebar_and_filterbar_removed", not any(removed), removed)
        bar = page.locator(".topbar").bounding_box()
        check("topbar_razor_thin", bool(bar) and bar["height"] <= 56, bar)
        map_box = page.locator("#map").bounding_box()
        check(
            "map_full_bleed",
            bool(map_box) and map_box["width"] >= 1430 and map_box["height"] >= 890,
            map_box,
        )
        placeholder = page.locator("#search-input").get_attribute("placeholder")
        check("search_placeholder", placeholder == placeholder_expected, placeholder)
        pill = page.locator("#status-pill").inner_text().replace("\n", " ")
        check("status_pill_served", served_label in pill and "tripwires" in pill, pill)
        world = page.locator("#btn-world")
        check("world_view_button", world.inner_text().strip() == "World View")
        check(
            "no_add_camera_control",
            page.locator("#btn-add-cam").count() == 0
            and page.get_by_text("+ Camera", exact=True).count() == 0,
        )
        brand_box = page.locator(".brand").bounding_box()
        world_box = world.bounding_box()
        search_box = page.locator("#search-form").bounding_box()
        check(
            "world_view_right_of_logo",
            bool(brand_box and world_box and search_box)
            and brand_box["x"] + brand_box["width"] <= world_box["x"] + 1
            and world_box["x"] + world_box["width"] <= search_box["x"] + 1,
            {"brand": brand_box, "world": world_box, "search": search_box},
        )

        # --- cmd/ctrl+K opens the unified command palette ---
        page.keyboard.press("Control+k")
        page.wait_for_selector("#palette:not(.is-hidden)", timeout=10000)
        palette_items = page.locator("#palette .palette-item").count()
        check("palette_opens_on_ctrl_k", palette_items >= 1, palette_items)
        page.screenshot(path=str(out / "02-palette.png"))

        # --- jump to Times Square through the palette (no breadcrumb dropdown) ---
        page.fill("#search-input", "Times Square")
        page.wait_for_timeout(250)
        city = page.locator("#palette .palette-item").filter(has_text="Times Square").first
        check("palette_lists_city", city.count() == 1)
        city.click()
        page.wait_for_function("document.body.dataset.clusterReady === 'times_square'", timeout=45000)
        page.wait_for_timeout(1400)
        page.screenshot(path=str(out / "03-city.png"))
        check(
            "city_view_no_sidebar",
            page.evaluate("() => !document.getElementById('left-card') && document.body.dataset.level === '2'"),
        )

        # --- a camera from a newly loaded regional catalogue city ---
        page.click("#search-input")
        page.fill("#search-input", "A4 Leiden")
        page.wait_for_selector("#palette .palette-item", timeout=20000)
        catalog_item = page.locator("#palette .palette-item").filter(has_text="A4 Leiden").first
        check("palette_lists_catalog_camera", catalog_item.count() == 1)
        catalog_item.click()
        page.wait_for_selector("#right-card:not(.is-hidden)", timeout=45000)
        page.wait_for_function("document.body.dataset.level === '3'", timeout=45000)
        page.wait_for_timeout(1200)
        catalog_title = page.locator("#right-title").inner_text()
        check("catalog_camera_opens", "A4 Leiden" in catalog_title, catalog_title)
        catalog_state = page.evaluate(
            "() => ({ n: window.__overlookState.cameras.length, cluster: window.__overlookState.cluster,"
            " mapped: window.__overlookState.cameras.filter(c => c.has_coordinates).length })"
        )
        check("catalog_city_loaded", catalog_state["cluster"] == "netherlands_rws" and catalog_state["n"] >= 20, catalog_state)
        check("catalog_city_beacons_mappable", catalog_state["mapped"] == catalog_state["n"], catalog_state)
        page.screenshot(path=str(out / "04-catalog-camera.png"))
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)

        # --- open a live camera through the palette ---
        page.click("#search-input")
        page.fill("#search-input", "NYC DOT Broadway @ 45")
        page.wait_for_timeout(250)
        cam = page.locator("#palette .palette-item").filter(has_text="Broadway @ 45").first
        check("palette_lists_camera", cam.count() >= 1, cam.count())
        cam.click()
        page.wait_for_selector("#right-card:not(.is-hidden)", timeout=30000)
        page.wait_for_function("document.getElementById('feed-img').naturalWidth > 0", timeout=30000)
        page.wait_for_timeout(600)
        page.screenshot(path=str(out / "04-camera.png"))

        actions = page.locator(".feed-actions .btn")
        action_labels = [actions.nth(i).inner_text().strip() for i in range(actions.count())]
        check(
            "four_camera_actions",
            action_labels == ["Detect", "Track Across Cams", "Add Tripwire", "Copy CLI"],
            action_labels,
        )
        details_open = page.evaluate("() => document.getElementById('cam-details').open")
        check("details_collapsed_by_default", details_open is False, details_open)
        # Zero overlay chrome inside the video box: only the frame, the canvas
        # and the (hidden) empty-state may live there.
        feed_children = page.evaluate(
            "() => [...document.getElementById('feed-wrap').children].map(el => el.id || el.tagName)"
        )
        check("feed_unobstructed", feed_children == ["feed-img", "feed-canvas", "feed-empty"], feed_children)
        check("feed_foot_removed", page.locator(".feed-foot").count() == 0)
        check("feed_empty_hidden", page.evaluate("() => document.getElementById('feed-empty').classList.contains('is-hidden')"))

        # --- details expands on demand ---
        page.click("#cam-details summary")
        page.wait_for_function("() => document.getElementById('cam-details').open", timeout=10000)
        page.wait_for_timeout(900)
        page.screenshot(path=str(out / "05-details.png"))
        info = page.locator("#pane-info").inner_text()
        check("details_renders_info", "Status" in info and len(info) > 20, info[:120])

        # Global camera search: a Hong Kong camera shows up while in New York.
        page.click("#search-input")
        page.fill("#search-input", "Aberdeen Tunnel")
        page.wait_for_selector("#palette .palette-item", timeout=15000)
        page.wait_for_timeout(700)
        page.screenshot(path=str(out / "06-global-camera-search.png"))
        kinds = page.evaluate(
            "() => [...document.querySelectorAll('#palette .palette-item')].map(el => "
            "el.querySelector('.palette-kind').textContent)"
        )
        labels = page.evaluate(
            "() => [...document.querySelectorAll('#palette .palette-item')].map(el => "
            "el.querySelector('.palette-label').textContent)"
        )
        check(
            "palette_finds_camera_in_another_city",
            "camera" in kinds and any("Aberdeen Tunnel" in label for label in labels),
            {"kinds": kinds, "labels": labels},
        )
        page.keyboard.press("Escape")

        # --- a large catalogue city pages in all cameras without dropping rows ---
        page.click("#search-input")
        page.fill("#search-input", "Florida 511")
        page.wait_for_selector("#palette .palette-item", timeout=20000)
        florida = page.locator("#palette .palette-item").filter(has_text="Florida 511 Traffic Cameras").first
        check("palette_lists_large_city", florida.count() == 1)
        florida.click()
        page.wait_for_function("document.body.dataset.clusterReady === 'florida'", timeout=45000)
        page.wait_for_function(
            "() => Number(document.body.dataset.clusterLoaded || 0) >= 3600", timeout=90000
        )
        page.wait_for_timeout(1200)
        florida_state = page.evaluate(
            "() => ({ n: window.__overlookState.cameras.length,"
            " mapped: window.__overlookState.cameras.filter(c => c.has_coordinates).length })"
        )
        check("large_city_all_pages_served", florida_state["n"] == 3669, florida_state)
        check("large_city_beacons_mappable", florida_state["mapped"] == florida_state["n"], florida_state)
        page.screenshot(path=str(out / "07-florida-catalog.png"))

        # Status pill survives navigation and still reports the catalogue.
        pill2 = page.locator("#status-pill").inner_text().replace("\n", " ")
        check("status_pill_stable", served_label in pill2, pill2)

        browser.close()

    check("no_page_errors", not page_errors, page_errors)
    check("no_console_errors", not console_errors, console_errors)

    report = {
        "ok": not failed,
        "url": args.url,
        "placeholder": placeholder_expected,
        "served_cameras": served,
        "checks": checks,
        "failed": failed,
        "page_errors": page_errors,
        "console_errors": console_errors,
        "resource_errors": resource_errors,
        "screenshots": sorted(p.name for p in out.glob("*.png")),
    }
    (out / "qa.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
