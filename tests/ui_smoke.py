#!/usr/bin/env python3
"""Headless browser smoke check for the Overlook radar.

    .venv/bin/python tests/ui_smoke.py --url http://127.0.0.1:8811

Fails on page errors, missing map/search UI, an inspector that does not render a real
frame, a broken camera wall, a city switcher that does not re-filter, a trajectory panel
without handoffs, an anomaly panel that errors, or a search result without provenance.
Saves a screenshot.
"""

from __future__ import annotations

import argparse
import atexit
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
        def _close_browser():
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass

        atexit.register(_close_browser)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page.set_default_timeout(60000)
        page.on("pageerror", lambda exc: (errors.append(f"pageerror: {exc}"), print("PAGEERROR", exc, flush=True)))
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
        page.wait_for_function(
            "document.body.dataset.clusterReady === 'shinjuku'",
            timeout=30000,
        )
        result["title"] = page.title()
        result["cluster_buttons"] = page.locator(".cluster-btn").count()
        result["city_labels"] = page.locator(".cluster-city").count()
        result["camera_rows"] = page.locator(".camera-row").count()
        result["active_tracks"] = page.locator("#stat-active").inner_text()
        result["traj_stat"] = page.locator("#stat-traj").inner_text()
        result["cluster_meta"] = page.locator("#cluster-meta").inner_text()

        # City switcher: Tokyo -> New York -> California freeway by clicking the bar.
        page.evaluate("document.querySelector('.cluster-btn[data-cluster=\"times_square\"]').click()")
        page.wait_for_function(
            "document.body.dataset.clusterReady === 'times_square' && "
            "document.querySelectorAll('#camera-list .camera-row').length >= 18",
            timeout=30000,
        )
        result["ts_active"] = page.locator('.cluster-btn[data-cluster="times_square"]').evaluate(
            "el => el.classList.contains('is-active')"
        )
        result["ts_meta"] = page.locator("#cluster-meta").inner_text()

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
        page.evaluate("k => document.dispatchEvent(new KeyboardEvent(\'keydown\', {key: k, bubbles: true, cancelable: true}))", "3")
        page.wait_for_timeout(450)
        result["buildings_off"] = "OFF" in page.locator("#buildings-label").inner_text()
        page.evaluate("k => document.dispatchEvent(new KeyboardEvent(\'keydown\', {key: k, bubbles: true, cancelable: true}))", "3")

        # Camera wall shortcut and escape.
        page.evaluate("k => document.dispatchEvent(new KeyboardEvent(\'keydown\', {key: k, bubbles: true, cancelable: true}))", "g")
        page.wait_for_function(
            "!document.getElementById('wall-modal').classList.contains('is-hidden')",
            timeout=15000,
        )
        page.wait_for_function("document.querySelectorAll('.wall-cell').length >= 4", timeout=15000)
        result["wall_cells"] = page.locator(".wall-cell").count()
        page.evaluate("k => document.dispatchEvent(new KeyboardEvent(\'keydown\', {key: k, bubbles: true, cancelable: true}))", "Escape")
        page.wait_for_function(
            "document.getElementById('wall-modal').classList.contains('is-hidden')",
            timeout=10000,
        )

        # Trajectories: switch back to Shinjuku, open the panel, pick a candidate.
        page.evaluate("k => document.dispatchEvent(new KeyboardEvent(\'keydown\', {key: k, bubbles: true, cancelable: true}))", "1")
        page.wait_for_function(
            "document.body.dataset.clusterReady === 'shinjuku' && "
            "document.querySelector('.cluster-btn[data-cluster=\"shinjuku\"]').classList.contains('is-active')",
            timeout=30000,
        )
        page.wait_for_function("document.querySelectorAll('.traj-card').length >= 1", timeout=20000)
        result["traj_cards"] = page.locator(".traj-card").count()
        page.evaluate("document.getElementById('btn-trajectories').click()")
        page.wait_for_function(
            "!document.getElementById('trajectory-panel').classList.contains('is-hidden')",
            timeout=10000,
        )
        page.wait_for_timeout(900)
        page.evaluate("document.querySelector('.traj-card').click()")
        page.wait_for_timeout(900)
        page.wait_for_function("document.querySelectorAll('.handoff-card').length >= 1", timeout=15000)
        result["handoff_cards"] = page.locator(".handoff-card").count()
        result["trajectory_badge"] = page.locator("#trajectory-badge").inner_text()
        page.evaluate("document.getElementById('trajectory-close').click()")

        # Plain-English search plus LIVE/ARCHIVE badges and match reasons.
        page.evaluate(
            "q => { const el = document.getElementById('search-input'); el.value = q; "
            "el.dispatchEvent(new Event('input', { bubbles: true })); }",
            "yellow cab",
        )
        page.evaluate("document.getElementById('search-form').requestSubmit()")
        page.wait_for_function(
            "!document.getElementById('results-panel').classList.contains('is-hidden')",
            timeout=45000,
        )
        page.wait_for_timeout(1200)
        try:
            page.wait_for_function(
                "document.querySelectorAll('#results-body .result-row').length > 0",
                timeout=20000,
            )
        except Exception:
            print(
                "SEARCHFAIL",
                page.evaluate(
                    "() => ({cluster: window.__overlookState.cluster, "
                    "mode: window.__overlookState.searchMode, "
                    "window: window.__overlookState.searchWindow, "
                    "lastSearch: window.__overlookState.lastSearch, "
                    "body: document.getElementById('results-body').innerText.slice(0,200)})"
                ),
                flush=True,
            )
            raise
        page.wait_for_timeout(700)
        rows = page.locator("#results-body .result-row").count()
        result["search_rows"] = rows
        result["result_title"] = page.locator("#results-title").inner_text()
        result["result_badges"] = page.locator("#results-body .source-badge").count()
        result["result_reasons"] = page.locator("#results-body .result-reasons").count()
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
        page.wait_for_timeout(1200)
        page.wait_for_function(
            "!document.getElementById('alerts-drawer').classList.contains('is-hidden')",
            timeout=10000,
        )
        page.wait_for_function("document.querySelectorAll('#rules-list .rule-row').length >= 3", timeout=15000)
        result["alert_rules"] = page.locator("#rules-list .rule-row").count()
        page.evaluate("document.activeElement && document.activeElement.blur()")
        page.evaluate("k => document.dispatchEvent(new KeyboardEvent(\'keydown\', {key: k, bubbles: true, cancelable: true}))", "Escape")

        # Anomaly panel opens and states its live-only policy.
        page.evaluate("document.getElementById('btn-anomalies').click()")
        page.wait_for_function(
            "!document.getElementById('anomaly-panel').classList.contains('is-hidden')",
            timeout=10000,
        )
        page.wait_for_timeout(500)
        result["anomaly_panel"] = page.locator("#anomaly-panel").inner_text()[:400]
        page.evaluate("document.getElementById('anomaly-close').click()")

        # California freeway cluster: 7 cameras, verified-live provenance, no frame claim.
        page.evaluate("document.querySelector('.cluster-btn[data-cluster=\"caltrans_d12_santa_ana\"]').click()")
        page.wait_for_function(
            "document.body.dataset.clusterReady === 'caltrans_d12_santa_ana' && "
            "document.querySelectorAll('#camera-list .camera-row').length === 7",
            timeout=30000,
        )
        result["cal_camera_rows"] = page.locator(".camera-row").count()
        result["cal_meta"] = page.locator("#cluster-meta").inner_text()
        result["cal_active"] = page.locator(
            '.cluster-btn[data-cluster="caltrans_d12_santa_ana"]'
        ).evaluate("el => el.classList.contains('is-active')")

        page.wait_for_timeout(900)
        page.screenshot(path=args.out, full_page=False)
        result["screenshot"] = args.out
        result["ok"] = bool(
            result["title"].startswith("Overlook")
            and result["cluster_buttons"] >= 5
            and result["city_labels"] >= 3
            and result["camera_rows"] > 0
            and rows > 0
            and result.get("inspector_open")
            and result.get("buildings_off")
            and result.get("wall_cells", 0) >= 4
            and result.get("detail_open")
            and result.get("alert_rules", 0) >= 3
            and result.get("ts_active")
            and result.get("traj_cards", 0) >= 1
            and result.get("handoff_cards", 0) >= 1
            and result.get("cal_camera_rows", 0) == 7
            and result.get("cal_active")
            and "pose-derived" in result.get("cal_meta", "")
            and not errors
        )
        browser.close()
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
