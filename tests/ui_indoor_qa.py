#!/usr/bin/env python3
"""Headless QA for the indoor Security console (dark spatial ops).

    .venv/bin/python tests/ui_indoor_qa.py --url http://127.0.0.1:8085

Opens Operations (outdoor) first, switches to Security, and checks the floor
plan cones/dots, timeline play-pause-reset, Live Wall, blind zones, footage
search chips, Re-ID abstention and the 15-minute report. Screenshots land in
reports/indoor-ops/.

Author: Angad Gill
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8085")
    ap.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parents[1] / "reports" / "indoor-ops"),
    )
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    page_errors: list[str] = []
    console_errors: list[str] = []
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
                console_errors.append(msg.text)
                if msg.type == "error" and "Failed to load resource" not in msg.text
                else None
            ),
        )

        page.goto(args.url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_function("document.body.dataset.ready === '1'", timeout=45000)

        # Outdoor Operations mode is the default and stays intact.
        check("outdoor_default", page.evaluate("() => document.body.dataset.mode") == "ops")
        check("mode_toggle_labels", page.locator("#mode-ops").inner_text().strip() == "Operations"
              and page.locator("#mode-security").inner_text().strip() == "Security")

        page.click("#mode-security")
        page.wait_for_function("document.body.dataset.indoorReady === '1'", timeout=45000)
        page.wait_for_selector("#indoor-panel:not(.is-hidden)", timeout=15000)
        page.wait_for_timeout(800)

        cones = page.locator("#indoor-plan .indoor-cone").count()
        check("fov_cones_rendered", cones >= 4, cones)
        zone_shapes = page.locator("#indoor-plan [data-zone-shape]").count()
        check("zone_polygons_rendered", zone_shapes >= 4, zone_shapes)
        dots = page.locator("#indoor-plan .indoor-person-dot").count()
        check("people_dots_rendered", dots >= 3, dots)
        headcount = page.locator("#indoor-headcount").inner_text().strip()
        check("live_headcount_positive", headcount.isdigit() and int(headcount) >= 1, headcount)
        blind_text = page.locator("#indoor-blind-box").inner_text()
        check("blind_zones_not_measured", "Not measured" in blind_text, blind_text[:120])
        check("synthetic_labelled", "SYNTHETIC" in page.locator("#indoor-source-pill").inner_text())
        check("live_camera_count", page.locator("#indoor-cam-live").inner_text().strip() not in ("", "0"))
        page.screenshot(path=str(out / "indoor-console.png"))

        # Timeline: play advances the clock, pause stops it, reset returns to start.
        clock_before = page.locator("#indoor-clock").inner_text()
        page.click("#indoor-play")
        page.wait_for_timeout(700)
        clock_playing = page.locator("#indoor-clock").inner_text()
        page.click("#indoor-play")  # pause
        page.wait_for_timeout(300)
        clock_paused_a = page.locator("#indoor-clock").inner_text()
        page.wait_for_timeout(400)
        clock_paused_b = page.locator("#indoor-clock").inner_text()
        check("play_advances_clock", clock_playing != clock_before, [clock_before, clock_playing])
        check("pause_holds_clock", clock_paused_a == clock_paused_b, [clock_paused_a, clock_paused_b])
        page.click("#indoor-reset")
        page.wait_for_timeout(200)
        check("reset_returns_to_start", "T+0m" in page.locator("#indoor-clock").inner_text(),
              page.locator("#indoor-clock").inner_text())

        # Live Wall with camera thumbnails.
        page.click("#indoor-view-wall")
        page.wait_for_selector("#indoor-wall:not(.is-hidden)", timeout=10000)
        tiles = page.locator("#indoor-wall .indoor-tile").count()
        check("live_wall_tiles", tiles >= 4, tiles)
        check("thumbnails_blurred_note", page.locator("#indoor-wall .blur-note").count() == tiles)
        page.screenshot(path=str(out / "indoor-live-wall.png"))
        page.click("#indoor-view-plan")

        # Plain-English search with example chips.
        chip = page.locator("#indoor-chips .indoor-chip").first
        check("search_chips_present", page.locator("#indoor-chips .indoor-chip").count() >= 3)
        chip.click()
        page.wait_for_timeout(300)
        results = page.locator("#indoor-search-results .indoor-result").count()
        check("search_results_rendered", results >= 1, results)

        # Calibrated Re-ID abstention readout.
        reid = page.locator("#indoor-reid").inner_text()
        check("reid_abstention_shown", "ABSTAINED" in reid and "Not a match" in reid, reid[:160])

        # One-click 15-minute ops report; blind zones stay Not measured there too.
        page.click("#indoor-report-btn")
        page.wait_for_selector("#indoor-report:not(.is-hidden)", timeout=10000)
        report = page.locator("#indoor-report").inner_text()
        check("ops_report_15m_shown", "last 15 minutes" in report and "peak" in report, report[:160])
        check("ops_report_blind_not_zero", "Not measured" in report, report[:200])
        page.screenshot(path=str(out / "indoor-report.png"))

        # Back to Operations: outdoor map returns.
        page.click("#mode-ops")
        page.wait_for_timeout(300)
        check("back_to_operations", page.evaluate("() => document.body.dataset.mode") == "ops"
              and page.evaluate("() => document.getElementById('indoor-panel').classList.contains('is-hidden')"))

        browser.close()

    check("no_page_errors", not page_errors, page_errors)
    check("no_console_errors", not console_errors, console_errors)

    report = {
        "ok": not failed,
        "url": args.url,
        "checks": checks,
        "failed": failed,
        "page_errors": page_errors,
        "console_errors": console_errors,
        "screenshots": sorted(p.name for p in out.glob("*.png")),
    }
    (out / "qa.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
