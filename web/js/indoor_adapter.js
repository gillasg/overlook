// Indoor contract adapter — the ONE place the replay contract is translated.
//
// Author: Angad Gill
//
// Assumed contract (see docs/indoor-contract.md). Worker 2A's real contract may
// land under data/indoor_demo/ with any of these field spellings; this module
// normalises all of them so the console in indoor.js never changes:
//
//   {
//     floor?: {id, name, width_m, height_m},
//     width_m?/height_m?,                    // floor size at the top level
//     cameras: [{id, name, x, y, fov_deg, heading_deg, range_m?, thumbnail_url?}],
//     zones: [{id, name, polygon: [[x, y], ...], measured: bool}],
//     detections?: [{track_id, camera_id, t, x, y, zone_id?, label?}],
//     trajectories?: [{track_id|id, camera_id, points: [{t, x, y}]} |
//                      {track_id, samples: [{t, x, y}]}],
//     headcounts?: {zoneId: [{t, count}]} | [{zone_id, series: [{t, count}]}] |
//                   [{t, zone_id, count}],
//     searchIndex?: [{id, camera_id, t, zone_id, description, score?}],
//     reid?: {threshold, candidates: [{from_track, to_track, similarity, decision?}]},
//     opsReport15m?: {...},
//     timeline?: {duration_s, start_label},
//     synthetic?: bool, label?: string,
//   }
//
// Coordinates are metres. heading_deg is a compass heading: 0 = north (-y on
// the plan), increasing clockwise, so a point at range r is
// (x + r*sin(h), y - r*cos(h)). Times `t` are seconds from the timeline start.
//
// HARD RULES honoured here:
//   - A zone with measured=false keeps count === null everywhere. It is never
//     coerced to 0 ("Not measured" is not zero).
//   - A Re-ID candidate below the calibrated threshold is "abstained". The
//     adapter never upgrades an abstention into a match.

export const DEFAULT_REID_THRESHOLD = 0.72;

const num = (v, fallback = null) => {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
};

const str = (v, fallback = "") => (v == null || v === "" ? fallback : String(v));

export function pointInPolygon(x, y, polygon) {
  if (!polygon?.length) return false;
  let inside = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const [xi, yi] = polygon[i];
    const [xj, yj] = polygon[j];
    const intersects = yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi;
    if (intersects) inside = !inside;
  }
  return inside;
}

/** FOV cone polygon points (metres) for a camera, compass heading convention. */
export function conePoints(cam, rangeM = null) {
  const range = num(rangeM ?? cam.range_m, 12) || 12;
  const half = (num(cam.fov_deg, 60) || 60) / 2;
  const heading = num(cam.heading_deg, 0) || 0;
  const pt = (deg) => {
    const rad = (deg * Math.PI) / 180;
    return [cam.x + range * Math.sin(rad), cam.y - range * Math.cos(rad)];
  };
  const steps = 16;
  const pts = [[cam.x, cam.y]];
  for (let i = 0; i <= steps; i++) pts.push(pt(heading - half + (i * (half * 2)) / steps));
  return pts;
}

function normaliseCameras(raw) {
  return (raw?.cameras || []).map((c) => ({
    id: str(c.id || c.camera_id),
    name: str(c.name || c.id || c.camera_id, "Camera"),
    x: num(c.x, 0) || 0,
    y: num(c.y, 0) || 0,
    fov_deg: num(c.fov_deg ?? c.fov, 60) || 60,
    heading_deg: num(c.heading_deg ?? c.heading, 0) || 0,
    range_m: num(c.range_m ?? c.range, 12) || 12,
    thumbnail_url: c.thumbnail_url || c.thumbnail || c.frame_url || null,
    online: c.online !== false,
  }));
}

function normaliseZones(raw) {
  return (raw?.zones || []).map((z) => {
    const polygon = (z.polygon || z.points || [])
      .map((p) => [num(Array.isArray(p) ? p[0] : p.x, 0) || 0, num(Array.isArray(p) ? p[1] : p.y, 0) || 0]);
    return {
      id: str(z.id || z.zone_id),
      name: str(z.name || z.id || z.zone_id, "Zone"),
      polygon,
      // measured defaults to true; explicit false (or "Not measured") stays unmeasured.
      measured: !(z.measured === false || z.measured === "not_measured" || /not measured/i.test(String(z.status || ""))),
    };
  });
}

function normalisePoints(raw) {
  const byTrack = new Map(); // track_id -> {track_id, label, points:[{t,x,y,camera_id,zone_id}]}
  const add = (trackId, pt, extra = {}) => {
    const t = num(pt.t ?? pt.time ?? pt.timestamp);
    const x = num(pt.x);
    const y = num(pt.y);
    if (t == null || x == null || y == null || !trackId) return;
    if (!byTrack.has(trackId)) byTrack.set(trackId, { track_id: String(trackId), label: extra.label || "person", points: [] });
    byTrack.get(trackId).points.push({
      t, x, y,
      camera_id: pt.camera_id || extra.camera_id || null,
      zone_id: pt.zone_id || extra.zone_id || null,
    });
  };
  for (const d of raw?.detections || []) add(d.track_id || d.id, d, d);
  for (const tr of raw?.trajectories || []) {
    const pts = tr.points || tr.samples || tr.path || [];
    for (const p of pts) add(tr.track_id || tr.id || tr.trajectory_id, p, { ...tr, label: tr.label || tr.class_name });
  }
  // Detached single points grouped by track_id with an `at`/`position` spelling.
  for (const t of byTrack.values()) t.points.sort((a, b) => a.t - b.t);
  return [...byTrack.values()];
}

function normaliseHeadcounts(raw, zones) {
  // Returns Map zone_id -> [{t, count|null}] sorted by t. Unmeasured zones are
  // forced to null counts whatever the payload claims.
  const out = new Map();
  const push = (zoneId, t, count) => {
    if (!out.has(zoneId)) out.set(zoneId, []);
    out.get(zoneId).push({ t, count });
  };
  const hc = raw?.headcounts || raw?.headcountsPerZone || raw?.zone_headcounts;
  if (Array.isArray(hc)) {
    for (const row of hc) {
      if (Array.isArray(row.series)) for (const p of row.series) push(row.zone_id || row.id, num(p.t), p.count ?? null);
      else push(row.zone_id || row.id, num(row.t), row.count ?? null);
    }
  } else if (hc && typeof hc === "object") {
    for (const [zoneId, series] of Object.entries(hc)) {
      if (Array.isArray(series)) for (const p of series) push(zoneId, num(p.t ?? p.time), p.count ?? p.value ?? null);
    }
  }
  // Inline per-zone history, e.g. zones[].headcount_series.
  for (const z of raw?.zones || []) {
    const series = z.headcount_series || z.headcounts || z.history;
    if (Array.isArray(series)) for (const p of series) push(z.id || z.zone_id, num(p.t), p.count ?? null);
  }
  for (const [zoneId, series] of out) {
    series.sort((a, b) => a.t - b.t);
    out.set(zoneId, series);
  }
  const zoneById = new Map(zones.map((z) => [z.id, z]));
  for (const zone of zones) {
    if (!zone.measured) {
      // Keep timestamps if supplied, but the count is honestly unknown.
      const series = (out.get(zone.id) || []).map((p) => ({ t: p.t, count: null }));
      out.set(zone.id, series.length ? series : [{ t: 0, count: null }]);
    } else if (!out.has(zone.id)) {
      void zoneById;
      out.set(zone.id, []);
    }
  }
  return out;
}

function normaliseReid(raw) {
  const reid = raw?.reid || raw?.reId || {};
  const threshold = num(reid.threshold, DEFAULT_REID_THRESHOLD) ?? DEFAULT_REID_THRESHOLD;
  const candidates = (reid.candidates || raw?.reidCandidates || []).map((c) => {
    const similarity = num(c.similarity ?? c.score, 0) || 0;
    let decision = c.decision || c.state || null;
    if (decision !== "matched" && decision !== "abstained") {
      decision = similarity >= threshold ? "matched" : "abstained";
    }
    // Never promote a below-threshold candidate the payload left undecided, and
    // never present an abstention as a match.
    if (decision === "matched" && similarity < threshold) decision = "abstained";
    return {
      from_track: str(c.from_track || c.fromTrack || c.track_a || c.a),
      to_track: str(c.to_track || c.toTrack || c.track_b || c.b),
      similarity,
      decision,
      reason: str(c.reason || c.note || ""),
    };
  });
  return { threshold, candidates };
}

export function normaliseIndoor(raw) {
  const payload = raw || {};
  const floorRaw = payload.floor || {};
  const cameras = normaliseCameras(payload);
  const zones = normaliseZones(payload);
  const tracks = normalisePoints(payload);
  const headcounts = normaliseHeadcounts(payload, zones);

  // Floor size: explicit floor, else the camera/zone extent padded.
  let width = num(floorRaw.width_m ?? payload.width_m, 0) || 0;
  let height = num(floorRaw.height_m ?? payload.height_m, 0) || 0;
  if (!width || !height) {
    const xs = [...cameras.map((c) => c.x), ...zones.flatMap((z) => z.polygon.map((p) => p[0]))];
    const ys = [...cameras.map((c) => c.y), ...zones.flatMap((z) => z.polygon.map((p) => p[1]))];
    width = width || (xs.length ? Math.max(...xs) + 2 : 36);
    height = height || (ys.length ? Math.max(...ys) + 2 : 24);
  }

  const allT = tracks.flatMap((t) => t.points.map((p) => p.t));
  const duration = num(payload.timeline?.duration_s ?? payload.duration_s, allT.length ? Math.max(...allT) : 3600) || 3600;

  const searchIndex = (payload.searchIndex || payload.search_index || payload.search || []).map((s) => ({
    id: str(s.id || `${s.track_id || "x"}-${s.t ?? ""}`),
    track_id: s.track_id || s.id || null,
    camera_id: s.camera_id || null,
    zone_id: s.zone_id || null,
    t: num(s.t ?? s.time, 0) || 0,
    label: str(s.label || s.class_name, "person"),
    description: str(s.description || s.text || s.caption || s.label, ""),
    score: num(s.score ?? s.similarity, null),
  }));

  return {
    synthetic: payload.synthetic === true,
    label: str(payload.label || payload.title, payload.synthetic ? "Synthetic demo replay" : "Indoor replay"),
    author: str(payload.author, ""),
    floor: {
      id: str(floorRaw.id, "floor-1"),
      name: str(floorRaw.name, "Level 1"),
      width_m: width,
      height_m: height,
    },
    cameras,
    zones,
    zoneById: new Map(zones.map((z) => [z.id, z])),
    cameraById: new Map(cameras.map((c) => [c.id, c])),
    tracks,
    headcounts, // Map<zone_id, [{t, count|null}]>
    searchIndex,
    reid: normaliseReid(payload),
    opsReport15m: payload.opsReport15m || payload.ops_report_15m || null,
    timeline: {
      duration_s: duration,
      start_label: str(payload.timeline?.start_label || payload.start_label, "09:00"),
    },
  };
}

/** Person positions at time t: the latest sampled point at or before t per track. */
export function tracksAtTime(model, t) {
  const out = [];
  for (const track of model.tracks) {
    let current = null;
    for (const p of track.points) {
      if (p.t <= t) current = p;
      else break;
    }
    if (current) out.push({ track_id: track.track_id, label: track.label, ...current });
  }
  return out;
}

/** Headcount for one zone at time t. Unmeasured zones always return null. */
export function zoneCountAt(model, zoneId, t) {
  const zone = model.zoneById.get(zoneId);
  if (!zone || !zone.measured) return null;
  const series = model.headcounts.get(zoneId) || [];
  let value = null;
  for (const p of series) {
    if (p.t <= t) value = p.count;
    else break;
  }
  if (value != null) return value;
  // Fall back to counting tracked people inside the polygon at time t.
  return tracksAtTime(model, t).filter((p) => pointInPolygon(p.x, p.y, zone.polygon)).length;
}

/** Total live headcount across measured zones at time t (never includes blind zones). */
export function totalHeadcountAt(model, t) {
  let total = 0;
  for (const zone of model.zones) {
    if (!zone.measured) continue;
    total += zoneCountAt(model, zone.id, t) || 0;
  }
  return total;
}

/** Keyword-ranked plain-English search over the replay index (SigLIP-style demo). */
export function searchFootage(model, query, limit = 5) {
  const tokens = String(query || "").toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  if (!tokens.length || !model.searchIndex.length) return [];
  const stop = new Set(["person", "people", "the", "a", "an", "near", "in", "on", "at"]);
  const scored = model.searchIndex.map((entry) => {
    const hay = `${entry.description} ${entry.label} ${entry.camera_id || ""} ${entry.zone_id || ""}`.toLowerCase();
    let hits = 0;
    for (const tok of tokens) if (hay.includes(tok)) hits += stop.has(tok) ? 0.25 : 1;
    const keywordScore = hits / Math.max(1, tokens.length);
    const score = entry.score != null ? entry.score : Math.min(0.99, 0.35 + keywordScore * 0.6);
    return { ...entry, _hits: hits, _score: score };
  }).filter((e) => e._hits > 0);
  scored.sort((a, b) => b._score - a._score || b._hits - a._hits);
  return scored.slice(0, limit).map(({ _hits, _score, ...rest }) => ({ ...rest, score: _score }));
}

/** Trailing-15-minute report built from the model when no fixture report exists. */
export function buildOpsReport15m(model, endT) {
  const start = Math.max(0, endT - 900);
  const zones = model.zones.map((zone) => {
    if (!zone.measured) return { zone_id: zone.id, name: zone.name, peak: null, mean: null, note: "Not measured" };
    const counts = (model.headcounts.get(zone.id) || [])
      .filter((p) => p.t >= start && p.t <= endT && p.count != null)
      .map((p) => p.count);
    if (!counts.length) {
      const now = zoneCountAt(model, zone.id, endT);
      return { zone_id: zone.id, name: zone.name, peak: now, mean: now };
    }
    return {
      zone_id: zone.id,
      name: zone.name,
      peak: Math.max(...counts),
      mean: Math.round((counts.reduce((a, b) => a + b, 0) / counts.length) * 10) / 10,
    };
  });
  return { window_label: `T+${Math.round(start / 60)}m–T+${Math.round(endT / 60)}m`, zones, highlights: [] };
}

export function fmtClock(model, t) {
  const [h, m] = (model?.timeline?.start_label || "09:00").split(":").map(Number);
  const base = (Number.isFinite(h) ? h * 60 : 540) + (Number.isFinite(m) ? m : 0);
  const total = base + Math.floor(t / 60);
  const hh = String(Math.floor(total / 60) % 24).padStart(2, "0");
  const mm = String(total % 60).padStart(2, "0");
  return `${hh}:${mm}`;
}
