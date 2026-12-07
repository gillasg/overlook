#!/usr/bin/env python3
"""Headless browser smoke check for the Overlook radar.

    .venv/bin/python tests/ui_smoke.py --url http://127.0.0.1:8812

Fails on page errors, missing map/search UI, an inspector that does not render a real
frame, a broken camera wall, or a detail panel that does not open. Saves a screenshot.
"""

from __future__ import annotations

import argparse
import json

from playwright.sync_api import sync_playwright


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8811")
    ap.add_argument("--out", default="/tmp/overlook_ui.png")
    args = ap.parse_args()

    errors: list[str] = []
    result = {"ok": False, "url": args.url, "errors": errors}
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            executable_path="/usr/bin/google-chrome",
            args=[
                "--enable-unsafe-swiftshader",
                "--use-gl=swiftshader",
                "--disable-dev-shm-usage",
            ],
        )
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page.set_default_timeout(60000)
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.on(
            "console",
            lambda msg: errors.append(f"console.{msg.type}: {msg.text}")
            if msg.type in ("error",) and "Failed to load resource" not in msg.text
            else None,
        )
        page.goto(args.url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector("#map canvas", timeout=45000)
        page.wait_for_function(
            "document.getElementById('stat-active') && document.getElementById('stat-active').textContent !== '--'",
            timeout=45000,
        )
        result["title"] = page.title()
        result["cluster_buttons"] = page.locator(".cluster-btn").count()
        result["camera_rows"] = page.locator(".camera-row").count()
        result["active_tracks"] = page.locator("#stat-active").inner_text()

        # Switch cluster and confirm the UI follows.
        page.locator('.cluster-btn[data-cluster="times_square"]').click(no_wait_after=True)
        page.wait_for_function(
            "document.querySelectorAll('#camera-list .camera-row').length >= 18",
            timeout=20000,
        )
        result["ts_active"] = page.locator('.cluster-btn[data-cluster="times_square"]').evaluate(
            "el => el.classList.contains('is-active')"
        )

        # Open the docked live feed inspector on a camera with a verified cached frame.
        page.evaluate("document.querySelector('.camera-row[data-camera-id=\"ts-dot-053e8995\"]').click()")
        page.wait_for_function(
            "!document.getElementById('inspector').classList.contains('is-hidden')",
            timeout=20000,
        )
        page.wait_for_function(
            "document.getElementById('inspector-img').naturalWidth > 0",
            timeout=20000,
        )
        result["inspector_open"] = True
        result["inspector_badge"] = page.locator("#inspector-badge").inner_text()
        result["inspector_telemetry"] = page.locator("#inspector-telemetry").inner_text()
        page.evaluate("document.getElementById('inspector-close').click()")

        # 3D building toggle shortcut.
        page.keyboard.press("3")
        page.wait_for_timeout(450)
        result["buildings_off"] = "OFF" in page.locator("#buildings-label").inner_text()
        page.keyboard.press("3")

        # Camera wall shortcut and escape.
        page.keyboard.press("g")
        page.wait_for_function(
            "!document.getElementById('wall-modal').classList.contains('is-hidden')",
            timeout=15000,
        )
        page.wait_for_function("document.querySelectorAll('.wall-cell').length >= 4", timeout=15000)
        result["wall_cells"] = page.locator(".wall-cell").count()
        page.keyboard.press("Escape")
        page.wait_for_function(
            "document.getElementById('wall-modal').classList.contains('is-hidden')",
            timeout=10000,
        )

        # Plain-English search plus LIVE/ARCHIVE badges.
        page.fill("#search-input", "yellow cab")
        page.press("#search-input", "Enter")
        page.wait_for_function(
            "!document.getElementById('results-panel').classList.contains('is-hidden')",
            timeout=45000,
        )
        page.wait_for_function(
            "document.querySelectorAll('#results-body .result-row').length > 0",
            timeout=20000,
        )
        page.wait_for_timeout(700)
        rows = page.locator("#results-body .result-row").count()
        result["search_rows"] = rows
        result["result_title"] = page.locator("#results-title").inner_text()
        result["result_badges"] = page.locator("#results-body .source-badge").count()
        if rows:
            page.evaluate("document.querySelector('#results-body .result-row').click()")
            page.wait_for_function(
                "!document.getElementById('detail-panel').classList.contains('is-hidden')",
                timeout=30000,
            )
            page.wait_for_timeout(500)
            result["detail_open"] = page.locator("#detail-panel:not(.is-hidden)").count() == 1
            result["detail_title"] = page.locator("#detail-body .track-title").inner_text()

        # Alert drawer opens and renders the default rules.
        page.evaluate("document.getElementById('btn-alerts').click()")
        page.wait_for_function(
            "!document.getElementById('alerts-drawer').classList.contains('is-hidden')",
            timeout=10000,
        )
        page.wait_for_function("document.querySelectorAll('#rules-list .rule-row').length >= 3", timeout=15000)
        result["alert_rules"] = page.locator("#rules-list .rule-row").count()
        page.evaluate("document.activeElement && document.activeElement.blur()")
        page.keyboard.press("Escape")

        page.screenshot(path=args.out, full_page=False)
        result["screenshot"] = args.out
        result["ok"] = bool(
            result["title"].startswith("Overlook")
            and result["cluster_buttons"] == 3
            and result["camera_rows"] > 0
            and rows > 0
            and result.get("inspector_open")
            and result.get("buildings_off")
            and result.get("wall_cells", 0) >= 4
            and result.get("detail_open")
            and result.get("alert_rules", 0) >= 3
            and result.get("ts_active")
            and not errors
        )
        browser.close()
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
