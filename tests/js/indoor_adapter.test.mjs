// Indoor adapter contracts: variant spellings, Not-measured nulls, abstention.
// Author: Angad Gill

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  buildOpsReport15m,
  conePoints,
  normaliseIndoor,
  pointInPolygon,
  searchFootage,
  totalHeadcountAt,
  tracksAtTime,
  zoneCountAt,
} from "../../web/js/indoor_adapter.js";

const fixture = JSON.parse(readFileSync(new URL("../../web/indoor-demo.json", import.meta.url), "utf-8"));

test("bundled synthetic fixture normalises with labelled synthetic flag", () => {
  const model = normaliseIndoor(fixture);
  assert.equal(model.synthetic, true);
  assert.match(model.label, /Synthetic/);
  assert.equal(model.cameras.length, 6);
  assert.equal(model.zones.length, 6);
  assert.ok(model.tracks.length >= 5);
  assert.ok(model.timeline.duration_s >= 3600);
});

test("unmeasured zones keep null counts, never zero", () => {
  const model = normaliseIndoor(fixture);
  const blind = model.zones.filter((z) => !z.measured);
  assert.ok(blind.length >= 1);
  for (const zone of blind) {
    assert.equal(zoneCountAt(model, zone.id, 1800), null);
    assert.ok((model.headcounts.get(zone.id) || []).every((p) => p.count === null));
  }
  const total = totalHeadcountAt(model, 1800);
  assert.ok(Number.isInteger(total) && total >= 0);
});

test("trajectory-style payloads and alternate headcount shapes normalise", () => {
  const model = normaliseIndoor({
    cameras: [{ id: "c1", name: "Cam", x: 1, y: 1, fov_deg: 60, heading_deg: 90 }],
    zones: [
      { id: "z1", name: "Measured", polygon: [[0, 0], [10, 0], [10, 10], [0, 10]], measured: true },
      { id: "z2", name: "Blind", polygon: [[10, 0], [20, 0], [20, 10], [10, 10]], measured: false },
    ],
    trajectories: [
      { track_id: "a", camera_id: "c1", points: [{ t: 0, x: 5, y: 5 }, { t: 600, x: 15, y: 5 }] },
    ],
    headcounts: [{ zone_id: "z1", series: [{ t: 0, count: 1 }, { t: 600, count: 0 }] }],
  });
  assert.equal(tracksAtTime(model, 300)[0].x, 5);
  assert.equal(zoneCountAt(model, "z1", 600), 0);
  assert.equal(zoneCountAt(model, "z2", 600), null);
});

test("Re-ID below threshold abstains and is never promoted to a match", () => {
  const model = normaliseIndoor({
    ...fixture,
    reid: {
      threshold: 0.72,
      candidates: [
        { from_track: "a", to_track: "b", similarity: 0.4 },
        { from_track: "a", to_track: "c", similarity: 0.4, decision: "matched" },
        { from_track: "a", to_track: "d", similarity: 0.9 },
      ],
    },
  });
  const byTo = new Map(model.reid.candidates.map((c) => [c.to_track, c.decision]));
  assert.equal(byTo.get("b"), "abstained");
  assert.equal(byTo.get("c"), "abstained");
  assert.equal(byTo.get("d"), "matched");
});

test("cone geometry follows the compass heading convention", () => {
  const cam = { x: 10, y: 10, fov_deg: 90, heading_deg: 0, range_m: 10 };
  const pts = conePoints(cam);
  // Heading 0 looks north (-y): the middle ray lands at (10, 0).
  const mid = pts[Math.floor(pts.length / 2)];
  assert.ok(Math.abs(mid[0] - 10) < 0.01 && Math.abs(mid[1]) < 0.01, JSON.stringify(mid));
  assert.equal(pointInPolygon(10, 5, pts), true);
  assert.equal(pointInPolygon(10, 15, pts), false);
});

test("footage search ranks the red-jacket description first-ish and ops report keeps blinds null", () => {
  const model = normaliseIndoor(fixture);
  const hits = searchFootage(model, "person in red jacket", 3);
  assert.ok(hits.length >= 1);
  assert.match(hits[0].description, /red jacket/);
  const report = buildOpsReport15m(model, 3600);
  const blindRows = report.zones.filter((z) => z.note === "Not measured");
  assert.ok(blindRows.length >= 1);
  assert.ok(blindRows.every((z) => z.peak === null));
});
