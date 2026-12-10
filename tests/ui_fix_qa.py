#!/usr/bin/env python3
"""Headless QA for the minimal UI fixes: top bar, cluster fit, tripwire delete.

    .venv/bin/python tests/ui_fix_qa.py --url http://127.0.0.1:8085

Writes screenshots and qa.json into reports/ui-fix-qa/ and fails on page or
console errors, on a missing/duplicated add-camera control, on a cluster that
does not contain every camera, or on a tripwire row that survives a delete
without a reload.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright


def _overview(url: str) -> dict:
    with urllib.request.urlopen(f"{url}/api/overview", timeout=20) as res:
        return json.loads(res.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8085")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "reports" / "ui-fix-qa"))
    ap.add_argument("--cluster", default="taiwan_freeway")
    args = ap.parse_args()

    overview = _overview(args.url)
    cluster_total = next(
        (c["camera_count"] for c in overview["clusters"] if c["id"] == args.cluster), 0
    )
    if not cluster_total:
        raise SystemExit(f"cluster {args.cluster} is not served")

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

        # --- top bar: no add-camera control, World View right of the logo ---
        check("no_add_camera_button", page.locator("#btn-add-cam").count() == 0)
        check("no_add_camera_text", page.get_by_text("+ Camera", exact=True).count() == 0)
        topbar_text = page.locator(".topbar").inner_text()
        check("topbar_has_no_add_camera", "+ Camera" not in topbar_text, topbar_text)
        world = page.locator("#btn-world")
        check("world_view_button", world.count() == 1 and world.inner_text().strip() == "World View")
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
        form_html = page.locator("#search-form").inner_html()
        check("search_field_not_stuffed", "<button" not in form_html and "btn-world" not in form_html)
        page.screenshot(path=str(out / "01-topbar.png"))
        page.screenshot(path=str(out / "01-topbar-crop.png"), clip={"x": 0, "y": 0, "width": 1440, "height": 64})

        # World View handler actually returns to level 1.
        page.locator("#btn-world").click()
        page.wait_for_function("document.body.dataset.level === '1'", timeout=15000)
        check("world_view_handler", page.evaluate("document.body.dataset.level") == "1")

        # --- cluster click: fit the whole camera set, never one camera ---
        page.click("#search-input")
        page.fill("#search-input", "Taiwan Freeway")
        page.wait_for_selector("#palette .palette-item", timeout=20000)
        city = page.locator("#palette .palette-item").filter(has_text="Taiwan Freeway").first
        check("palette_lists_cluster", city.count() == 1)
        city.click()
        page.wait_for_function(
            f"document.body.dataset.clusterReady === '{args.cluster}'", timeout=60000
        )
        page.wait_for_function(
            f"() => Number(document.body.dataset.clusterLoaded || 0) >= {cluster_total}",
            timeout=120000,
        )
        page.wait_for_timeout(2500)
        try:
            page.wait_for_function(
                "!document.getElementById('map').classList.contains('is-loading')", timeout=20000
            )
        except Exception:
            pass
        fit = page.evaluate(
            """() => {
              const s = window.__overlookState;
              const map = window.__overlookMap;
              const cams = (s.cameras || []).filter(c => Number.isFinite(c.lat) && Number.isFinite(c.lon));
              const bbox = cams.reduce((b, c) => ({
                minLon: Math.min(b.minLon, c.lon), maxLon: Math.max(b.maxLon, c.lon),
                minLat: Math.min(b.minLat, c.lat), maxLat: Math.max(b.maxLat, c.lat),
              }), { minLon: 180, maxLon: -180, minLat: 90, maxLat: -90 });
              const mb = map.getBounds();
              const inside = cams.every(c =>
                c.lon >= mb.getWest() - 1e-6 && c.lon <= mb.getEast() + 1e-6 &&
                c.lat >= mb.getSouth() - 1e-6 && c.lat <= mb.getNorth() + 1e-6);
              const rendered = map.queryRenderedFeatures({ layers: ['ov-camera'] }).length;
              return {
                cameras: cams.length, bbox, zoom: map.getZoom(), inside, rendered,
                mapBounds: { west: mb.getWest(), south: mb.getSouth(), east: mb.getEast(), north: mb.getNorth() },
                center: { lng: map.getCenter().lng, lat: map.getCenter().lat },
              };
            }"""
        )
        check("cluster_all_cameras_loaded", fit["cameras"] >= cluster_total, fit["cameras"])
        check("cluster_fit_contains_every_camera", fit["inside"] is True, fit["mapBounds"])
        check(
            "cluster_camera_dots_rendered",
            fit["rendered"] >= max(1, int(fit["cameras"] * 0.95)),
            fit["rendered"],
        )
        check(
            "cluster_fit_spans_bbox",
            fit["mapBounds"]["east"] - fit["mapBounds"]["west"] >= fit["bbox"]["maxLon"] - fit["bbox"]["minLon"],
            fit["bbox"],
        )
        check("cluster_fit_not_max_zoom", 4 <= fit["zoom"] < 16, fit["zoom"])
        checks["cluster_fit_numbers"] = {
            "ok": True,
            "detail": {
                "cluster": args.cluster,
                "cameras": fit["cameras"],
                "bbox": fit["bbox"],
                "zoom": round(fit["zoom"], 3),
                "map_bounds": fit["mapBounds"],
            },
        }
        page.screenshot(path=str(out / "02-cluster-fit.png"))

        # A camera dot inside the cluster is still its own affordance: clicking
        # one opens that camera's card instead of re-fitting the cluster.
        point = page.evaluate(
            """() => {
              const map = window.__overlookMap;
              const cam = window.__overlookState.cameras.find(c => Number.isFinite(c.lat) && Number.isFinite(c.lon));
              const p = map.project([cam.lon, cam.lat]);
              return { x: p.x, y: p.y, name: cam.name };
            }"""
        )
        page.mouse.click(point["x"], point["y"])
        page.wait_for_selector("#right-card:not(.is-hidden)", timeout=20000)
        page.wait_for_function("document.body.dataset.level === '3'", timeout=20000)
        check(
            "camera_click_opens_card",
            page.locator("#right-card").is_visible() and page.evaluate("document.body.dataset.level") == "3",
            point["name"],
        )
        page.keyboard.press("Escape")
        page.wait_for_function("document.body.dataset.level === '2'", timeout=20000)

        # --- tripwires drawer: plain labels + live optimistic delete ---
        page.locator("#btn-tripwires").click()
        page.wait_for_selector("#rules-drawer:not(.is-hidden)", timeout=15000)
        page.wait_for_timeout(800)
        drawer_text = page.locator("#rules-drawer").inner_text()
        check("tripwires_plain_labels", "Tripwires" in drawer_text and "Recent alerts" in drawer_text)
        check("tripwires_no_rule_jargon", "<h3>Rules</h3>" not in drawer_text and "Event log" not in drawer_text)
        page.screenshot(path=str(out / "03-tripwires.png"))

        probe_name = f"UI delete probe {int(time.time())}"
        created = page.request.post(
            f"{args.url}/api/alerts",
            data={"name": probe_name, "type": "crowd_threshold", "threshold": 3, "class_name": "person"},
        )
        assert created.ok, created.text()
        rule_id = created.json()["id"]
        page.locator("#rules-drawer #rules-close").click()
        page.locator("#btn-tripwires").click()
        page.wait_for_selector(f'#rules-list [data-rule="{rule_id}"]', timeout=20000)
        page.locator(f'#rules-list [data-rule="{rule_id}"] [data-act="delete"]').click()
        # No reload in this script between the click and these assertions.
        page.wait_for_selector(f'#rules-list [data-rule="{rule_id}"]', state="detached", timeout=5000)
        state_ids = page.evaluate("() => window.__overlookState.alerts.rules.map(r => r.id)")
        check("delete_row_gone_without_reload", rule_id not in state_ids and page.locator(f'[data-rule="{rule_id}"]').count() == 0, state_ids)
        page.wait_for_timeout(700)
        server_ids = [r["id"] for r in page.request.get(f"{args.url}/api/alerts").json()["rules"]]
        check("delete_persisted_to_server", rule_id not in server_ids)
        page.screenshot(path=str(out / "04-tripwires-deleted.png"))

        browser.close()

    check("no_page_errors", not page_errors, page_errors)
    check("no_console_errors", not console_errors, console_errors)

    report = {
        "ok": not failed,
        "url": args.url,
        "cluster": args.cluster,
        "cluster_cameras": cluster_total,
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
