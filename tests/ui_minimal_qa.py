#!/usr/bin/env python3
"""Headless QA for the minimalist Overlook UI (full-bleed map + one floating card).

    .venv/bin/python tests/ui_minimal_qa.py --url http://127.0.0.1:8085

Checks the razor-thin top bar, the unified command search, the 19,552-camera
status pill, the collapsed Details drawer and the four camera actions, and
writes screenshots plus a JSON report into reports/ui-minimal-qa/.

Fails on page errors, JavaScript console errors, or any failed UI assertion.
Resource-load noise (a missing tile/font/frame) is counted separately and does
not fail the run.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

PLACEHOLDER = "Search 19,552 cameras, cities, or actions..."


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8085")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "reports" / "ui-minimal-qa"))
    args = ap.parse_args()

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
        check("search_placeholder", placeholder == PLACEHOLDER, placeholder)
        pill = page.locator("#status-pill").inner_text().replace("\n", " ")
        check("status_pill_catalogue", "19,552 cams" in pill and "tripwires" in pill, pill)
        check("camera_button", page.locator("#btn-add-cam").inner_text().strip() == "+ Camera")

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

        # --- open a live camera through the palette ---
        page.click("#search-input")
        page.fill("#search-input", "NYC DOT Broadway @ 45")
        page.wait_for_timeout(250)
        cam = page.locator("#palette .palette-item").filter(has_text="Broadway @ 45").first
        check("palette_lists_camera", cam.count() == 1)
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

        # Status pill survives navigation and still reports the catalogue.
        pill2 = page.locator("#status-pill").inner_text().replace("\n", " ")
        check("status_pill_stable", "19,552 cams" in pill2, pill2)

        browser.close()

    check("no_page_errors", not page_errors, page_errors)
    check("no_console_errors", not console_errors, console_errors)

    report = {
        "ok": not failed,
        "url": args.url,
        "placeholder": PLACEHOLDER,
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
