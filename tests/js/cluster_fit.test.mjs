import test from "node:test";
import assert from "node:assert/strict";

import {
  TILE_SIZE,
  clusterBounds,
  clusterFit,
  fitZoom,
  project,
} from "../../web/js/cluster_fit.js";

// A sprawling freeway-style cluster: Taipei in the north, Kaohsiung in the
// south. A centroid snap at zoom 16 shows roughly one camera.
const TAIWAN_FREEWAY = [
  { id: "tw-north", lat: 25.0478, lon: 121.5170 },
  { id: "tw-west", lat: 24.1477, lon: 120.6736 },
  { id: "tw-south", lat: 22.6273, lon: 120.3014 },
  { id: "tw-east", lat: 23.9910, lon: 121.6112 },
  { id: "tw-mid", lat: 23.9036, lon: 120.6850 },
];

const VIEW = { width: 1440, height: 900, padding: 72 };

function projectedSpan(bounds) {
  const nw = project(bounds.maxLat, bounds.minLon);
  const se = project(bounds.minLat, bounds.maxLon);
  return {
    width: Math.abs(se.x - nw.x) * TILE_SIZE,
    height: Math.abs(se.y - nw.y) * TILE_SIZE,
  };
}

test("multi-camera cluster bbox contains every camera and fits the viewport", () => {
  const bounds = clusterBounds(TAIWAN_FREEWAY);
  assert.equal(bounds.count, TAIWAN_FREEWAY.length);
  for (const camera of TAIWAN_FREEWAY) {
    assert.ok(camera.lat >= bounds.minLat && camera.lat <= bounds.maxLat, camera.id);
    assert.ok(camera.lon >= bounds.minLon && camera.lon <= bounds.maxLon, camera.id);
  }
  assert.ok(bounds.maxLon - bounds.minLon > 1, "the cluster spans more than a city block");
  assert.ok(bounds.maxLat - bounds.minLat > 1, "the cluster spans more than a city block");

  const fit = clusterFit(TAIWAN_FREEWAY, VIEW);
  assert.equal(fit.kind, "fit");
  assert.ok(fit.zoom < 16, `a freeway cluster must not clamp to max zoom (got ${fit.zoom})`);

  // At the returned zoom the whole bbox is on screen inside the padded area.
  const span = projectedSpan(bounds);
  const scale = 2 ** fit.zoom;
  assert.ok(span.width * scale <= VIEW.width - VIEW.padding * 2 + 1e-6);
  assert.ok(span.height * scale <= VIEW.height - VIEW.padding * 2 + 1e-6);
});

test("cluster fit never centres on one camera when the set is spread out", () => {
  const bounds = clusterBounds(TAIWAN_FREEWAY);
  const fit = clusterFit(TAIWAN_FREEWAY, VIEW);
  assert.ok(Math.abs(fit.center.lat - bounds.center.lat) < 1e-9);
  assert.ok(Math.abs(fit.center.lon - bounds.center.lon) < 1e-9);
  const singles = TAIWAN_FREEWAY.filter(
    (camera) => camera.lat === fit.center.lat && camera.lon === fit.center.lon,
  );
  assert.equal(singles.length, 0);
});

test("single-camera cluster clamps to city zoom instead of max zoom", () => {
  const fit = clusterFit([{ id: "one", lat: 25.0478, lon: 121.5170 }], VIEW);
  assert.equal(fit.kind, "single");
  assert.equal(fit.count, 1);
  assert.ok(fit.zoom <= 14.2 + 1e-9, `single camera zoom ${fit.zoom} should be city level`);
  assert.ok(fit.zoom < 16, "a single camera must not jump to max zoom");
});

test("cameras without coordinates are ignored, and an empty set returns null", () => {
  const bounds = clusterBounds([
    ...TAIWAN_FREEWAY,
    { id: "no-geo", lat: null, lon: null },
  ]);
  assert.equal(bounds.count, TAIWAN_FREEWAY.length);
  assert.equal(clusterBounds([{ id: "no-geo", lat: null, lon: null }]), null);
  assert.equal(clusterFit([]), null);
});

test("fitZoom caps at the maximum and stays positive", () => {
  const tight = clusterBounds([
    { lat: 25.0, lon: 121.5 },
    { lat: 25.00001, lon: 121.50001 },
  ]);
  assert.equal(fitZoom(tight, 1440, 900, 72, 16), 16);
});
