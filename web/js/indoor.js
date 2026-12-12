// Indoor spatial ops console (Security mode) controller.
//
// Author: Angad Gill
//
// Renders the metre-space replay payload from /api/indoor through the single
// adapter in indoor_adapter.js. The outdoor MapLibre console (app.js) is the
// Operations mode and is untouched while this panel is hidden.
//
// Honesty rules enforced in the UI:
//   - unmeasured zones read "Not measured" everywhere, never 0;
//   - Re-ID candidates below threshold read "Abstained — not a match";
//   - thumbnails are blurred and no face identification is offered anywhere.

import { escapeHtml } from "./ui.js";
import {
  buildOpsReport15m,
  conePoints,
  fmtClock,
  normaliseIndoor,
  pointInPolygon,
  searchFootage,
  totalHeadcountAt,
  tracksAtTime,
  zoneCountAt,
} from "./indoor_adapter.js";

const EXAMPLE_QUERIES = [
  "person in red jacket",
  "person carrying a box",
  "person standing still",
  "two people in the concourse",
  "person carrying a bag",
];

const SVG_NS = "http://www.w3.org/2000/svg";
const PLAY_STEP_S = 6; // per 100ms tick: 1x replay = 1 minute of footage per second

const state = {
  model: null,
  loaded: false,
  loading: null,
  t: 1500,
  playing: false,
  timer: null,
  view: "plan",
  selectedZoneId: null,
  selectedCamId: null,
};
window.__indoorState = state;

function svgEl(tag, attrs = {}, parent = null) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (parent) parent.appendChild(el);
  return el;
}

function polygonArea(polygon) {
  let acc = 0;
  for (let i = 0; i < polygon.length; i++) {
    const [x0, y0] = polygon[i];
    const [x1, y1] = polygon[(i + 1) % polygon.length];
    acc += x0 * y1 - x1 * y0;
  }
  return Math.abs(acc / 2);
}

function centroid(polygon) {
  if (!polygon.length) return [0, 0];
  const x = polygon.reduce((a, p) => a + p[0], 0) / polygon.length;
  const y = polygon.reduce((a, p) => a + p[1], 0) / polygon.length;
  return [x, y];
}

function sparkPoints(values, width = 100, height = 26) {
  if (!values.length) return "";
  const max = Math.max(1, ...values);
  const step = values.length > 1 ? width / (values.length - 1) : 0;
  return values.map((v, i) => `${(i * step).toFixed(1)},${(height - 2 - (v / max) * (height - 5)).toFixed(1)}`).join(" ");
}

async function fetchIndoor() {
  const attempts = ["/api/indoor", "/indoor-demo.json"];
  let lastErr = null;
  for (const url of attempts) {
    try {
      const res = await fetch(url, { headers: { Accept: "application/json" } });
      if (res.ok) return normaliseIndoor(await res.json());
      lastErr = new Error(`${url}: ${res.status}`);
    } catch (err) {
      lastErr = err;
    }
  }
  throw lastErr || new Error("indoor replay unavailable");
}

async function ensureLoaded() {
  if (state.loaded) return;
  if (!state.loading) {
    state.loading = fetchIndoor()
      .then((model) => {
        state.model = model;
        state.loaded = true;
        state.t = Math.min(1500, model.timeline.duration_s / 2);
        const scrub = document.getElementById("indoor-scrub");
        if (scrub) {
          scrub.max = String(model.timeline.duration_s);
          scrub.value = String(state.t);
        }
        renderStatic();
        renderAt(state.t);
        runSearch("person in red jacket");
        document.body.dataset.indoorReady = "1";
      })
      .catch((err) => {
        state.loading = null;
        const note = document.getElementById("indoor-source");
        if (note) note.textContent = `Indoor replay unavailable: ${err.message}`;
      });
  }
  return state.loading;
}

/* ------------------------------------------------------------------ static render */

function renderStatic() {
  const m = state.model;
  document.getElementById("indoor-floor-name").textContent = m.floor.name;
  document.getElementById("indoor-source").textContent = m.label;
  const pill = document.getElementById("indoor-source-pill");
  pill.textContent = m.synthetic ? "SYNTHETIC DEMO" : "REPLAY";
  pill.classList.toggle("is-real", !m.synthetic);
  document.getElementById("indoor-cam-total").textContent = String(m.cameras.length);
  document.getElementById("indoor-cam-live").textContent = String(m.cameras.filter((c) => c.online).length);

  renderZoneList();
  renderCamList();
  renderPlanStatic();
  renderWall();
  renderZoneStats();
  renderBlindList();
  renderChips();
  renderReid();
}

function renderZoneList() {
  const m = state.model;
  const list = document.getElementById("indoor-zone-list");
  list.innerHTML = m.zones.map((z) => `
    <button type="button" role="option" aria-selected="${state.selectedZoneId === z.id}"
      class="indoor-zone-btn ${state.selectedZoneId === z.id ? "is-selected" : ""}" data-zone="${escapeHtml(z.id)}">
      <span class="indoor-swatch ${z.measured ? "" : "is-blind"}" aria-hidden="true"></span>
      <span class="grow">${escapeHtml(z.name)}
        <span class="sub">${Math.round(polygonArea(z.polygon))} m² · ${z.measured ? "measured" : "no camera"}</span></span>
      <span class="indoor-count-badge ${z.measured ? "" : "is-blind"}" data-zone-count="${escapeHtml(z.id)}">${z.measured ? "0" : "Not measured"}</span>
    </button>`).join("");
  list.querySelectorAll("[data-zone]").forEach((b) => b.addEventListener("click", () => {
    state.selectedZoneId = state.selectedZoneId === b.dataset.zone ? null : b.dataset.zone;
    renderZoneList();
    renderPlanStatic();
    renderAt(state.t);
  }));
}

function renderCamList() {
  const m = state.model;
  const list = document.getElementById("indoor-cam-list");
  list.innerHTML = m.cameras.map((c) => `
    <button type="button" class="indoor-cam-btn ${state.selectedCamId === c.id ? "is-selected" : ""}" data-cam="${escapeHtml(c.id)}">
      <span class="grow">${escapeHtml(c.name)}
        <span class="sub mono">${escapeHtml(c.id)} · ${c.fov_deg}° FOV · heading ${c.heading_deg}°</span></span>
      <span class="indoor-count-badge" data-cam-count="${escapeHtml(c.id)}">0</span>
    </button>`).join("");
  list.querySelectorAll("[data-cam]").forEach((b) => b.addEventListener("click", () => selectCamera(b.dataset.cam)));
}

function selectCamera(id) {
  state.selectedCamId = state.selectedCamId === id ? null : id;
  renderCamList();
  renderPlanStatic();
  renderWallSelection();
  renderAt(state.t);
}

function renderPlanStatic() {
  const m = state.model;
  const svg = document.getElementById("indoor-plan");
  svg.innerHTML = "";
  const W = m.floor.width_m;
  const H = m.floor.height_m;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const defs = svgEl("defs", {}, svg);
  const hatch = svgEl("pattern", { id: "indoor-hatch", width: 1.6, height: 1.6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
  svgEl("rect", { width: 0.45, height: 1.6, fill: "rgba(242,181,68,0.5)" }, hatch);

  // Metre grid every 2m, axis labels every 6m.
  const grid = svgEl("g", { stroke: "rgba(255,255,255,0.05)", "stroke-width": 0.06 }, svg);
  for (let x = 0; x <= W; x += 2) svgEl("line", { x1: x, y1: 0, x2: x, y2: H }, grid);
  for (let y = 0; y <= H; y += 2) svgEl("line", { x1: 0, y1: y, x2: W, y2: y }, grid);
  for (let x = 0; x <= W; x += 6) {
    const t = svgEl("text", { x, y: H - 0.5, class: "indoor-axis", "text-anchor": "middle" }, svg);
    t.textContent = `${x}m`;
  }
  for (let y = 0; y <= H; y += 6) {
    const t = svgEl("text", { x: 0.4, y: y + 1, class: "indoor-axis" }, svg);
    t.textContent = `${y}m`;
  }

  // Zones first (under cones and people).
  for (const zone of m.zones) {
    const selected = state.selectedZoneId === zone.id;
    const g = svgEl("g", { class: "indoor-plan-zone", "data-zone": zone.id }, svg);
    svgEl("polygon", {
      points: zone.polygon.map((p) => p.join(",")).join(" "),
      fill: zone.measured
        ? (selected ? "rgba(56,214,232,0.22)" : "rgba(47,214,143,0.09)")
        : "url(#indoor-hatch)",
      stroke: zone.measured ? (selected ? "#38d6e8" : "rgba(47,214,143,0.75)") : "#f2b544",
      "stroke-width": selected ? 0.28 : 0.16,
      "stroke-dasharray": zone.measured ? "none" : "0.9 0.5",
      "data-zone-shape": zone.id,
    }, g);
    const [cx, cy] = centroid(zone.polygon);
    const label = svgEl("text", {
      x: cx, y: cy, class: `indoor-zone-label ${zone.measured ? "" : "is-blind"}`, "text-anchor": "middle",
    }, g);
    label.textContent = zone.measured ? zone.name : `${zone.name} — Not measured`;
  }

  // Camera FOV cones + markers.
  for (const cam of m.cameras) {
    const selected = state.selectedCamId === cam.id;
    const pts = conePoints(cam);
    svgEl("polygon", {
      points: pts.map((p) => `${p[0].toFixed(2)},${p[1].toFixed(2)}`).join(" "),
      fill: selected ? "rgba(242,181,68,0.20)" : "rgba(56,214,232,0.10)",
      stroke: selected ? "#f2b544" : "rgba(56,214,232,0.55)",
      "stroke-width": selected ? 0.22 : 0.12,
      class: "indoor-cone",
      "data-cam-shape": cam.id,
    }, svg);
    svgEl("rect", {
      x: cam.x - 0.45, y: cam.y - 0.45, width: 0.9, height: 0.9, rx: 0.18,
      fill: "#0d1014", stroke: selected ? "#f2b544" : "#38d6e8", "stroke-width": 0.18,
      "data-cam-shape": cam.id,
    }, svg);
    const label = svgEl("text", { x: cam.x + 0.8, y: cam.y - 0.7, class: "indoor-cam-label" }, svg);
    label.textContent = cam.name;
  }

  svgEl("g", { id: "indoor-people" }, svg);
}

function renderWall() {
  const m = state.model;
  const wall = document.getElementById("indoor-wall");
  wall.innerHTML = m.cameras.map((c) => `
    <button type="button" class="indoor-tile ${state.selectedCamId === c.id ? "is-selected" : ""}" data-tile-cam="${escapeHtml(c.id)}">
      <span class="indoor-thumb">
        ${c.thumbnail_url ? `<img src="${escapeHtml(c.thumbnail_url)}" alt="" loading="lazy" />` : `<span class="frame"></span>`}
        <span class="blur-note">BLURRED · NO FACE ID</span>
        <span class="tile-count" data-tile-count="${escapeHtml(c.id)}">0</span>
      </span>
      <span class="indoor-tile-meta">
        <span>${escapeHtml(c.name)}<span class="sub">${escapeHtml(c.id)}</span></span>
        <span class="muted mono">${c.fov_deg}° · hdg ${c.heading_deg}°</span>
      </span>
    </button>`).join("");
  wall.querySelectorAll("[data-tile-cam]").forEach((b) => b.addEventListener("click", () => selectCamera(b.dataset.tileCam)));
}

function renderWallSelection() {
  document.querySelectorAll("[data-tile-cam]").forEach((el) => {
    el.classList.toggle("is-selected", el.dataset.tileCam === state.selectedCamId);
  });
}

function renderZoneStats() {
  const m = state.model;
  const box = document.getElementById("indoor-zone-stats");
  box.innerHTML = m.zones.map((z) => {
    if (!z.measured) {
      return `<div class="indoor-zone-stat" data-stat-zone="${escapeHtml(z.id)}">
        <span class="name">${escapeHtml(z.name)}</span>
        <span class="indoor-not-measured">Not measured</span>
      </div>`;
    }
    const values = (m.headcounts.get(z.id) || []).filter((p) => p.count != null).map((p) => p.count);
    return `<div class="indoor-zone-stat" data-stat-zone="${escapeHtml(z.id)}">
      <span class="name">${escapeHtml(z.name)}</span>
      <span class="count" data-stat-count="${escapeHtml(z.id)}">0</span>
      ${values.length ? `<svg class="spark" viewBox="0 0 100 26" preserveAspectRatio="none" aria-hidden="true"><polyline points="${sparkPoints(values)}" /></svg>` : ""}
    </div>`;
  }).join("");
}

function renderBlindList() {
  const m = state.model;
  const blind = m.zones.filter((z) => !z.measured);
  document.getElementById("indoor-blind-list").innerHTML = blind.length
    ? blind.map((z) => `<div class="indoor-blind-row"><span>${escapeHtml(z.name)}</span><span class="indoor-not-measured">Not measured</span></div>`).join("")
    : `<div class="indoor-blind-row"><span>None — every zone has a camera</span></div>`;
  document.getElementById("indoor-blind-box").classList.toggle("is-hidden", !blind.length);
}

function renderChips() {
  const box = document.getElementById("indoor-chips");
  box.innerHTML = EXAMPLE_QUERIES.map((q) => `<button type="button" class="indoor-chip" data-query="${escapeHtml(q)}">${escapeHtml(q)}</button>`).join("");
  box.querySelectorAll("[data-query]").forEach((b) => b.addEventListener("click", () => {
    document.getElementById("indoor-search-input").value = b.dataset.query;
    runSearch(b.dataset.query);
  }));
}

function renderReid() {
  const m = state.model;
  const box = document.getElementById("indoor-reid");
  const { threshold, candidates } = m.reid;
  if (!candidates.length) {
    box.innerHTML = `<div class="indoor-note">No cross-camera candidates in this replay.</div>`;
    return;
  }
  box.innerHTML = `<p class="indoor-note" style="margin:0 0 4px">Match only at similarity ≥ <b class="mono">${threshold.toFixed(2)}</b>; below that the console abstains.</p>` +
    candidates.map((c) => {
      const abstained = c.decision === "abstained";
      const pct = Math.max(0, Math.min(100, c.similarity * 100));
      return `<div class="indoor-reid-row" data-reid-decision="${c.decision}">
        <div class="indoor-reid-top">
          <span class="mono">${escapeHtml(c.from_track)} → ${escapeHtml(c.to_track)}</span>
          <span class="mono muted">sim ${c.similarity.toFixed(2)}</span>
          <span class="indoor-reid-verdict ${abstained ? "is-abstained" : "is-matched"}">${abstained ? "ABSTAINED" : "MATCHED"}</span>
        </div>
        <div class="indoor-reid-bar" aria-hidden="true">
          <i class="${abstained ? "is-abstained" : ""}" style="width:${pct}%"></i>
          <span class="thr" style="left:${threshold * 100}%"></span>
        </div>
        <div class="indoor-reid-reason">${abstained ? "Not a match — " : ""}${escapeHtml(c.reason || (abstained ? "below the calibrated threshold" : "above the calibrated threshold"))}</div>
      </div>`;
    }).join("");
}

/* ------------------------------------------------------------------ dynamic render */

function camerasInCone(m, people) {
  const counts = new Map(m.cameras.map((c) => [c.id, 0]));
  const cones = new Map(m.cameras.map((c) => [c.id, conePoints(c)]));
  for (const p of people) {
    for (const cam of m.cameras) {
      if (pointInPolygon(p.x, p.y, cones.get(cam.id))) {
        counts.set(cam.id, counts.get(cam.id) + 1);
        break;
      }
    }
  }
  return counts;
}

function renderAt(t) {
  const m = state.model;
  if (!m) return;
  state.t = Math.max(0, Math.min(m.timeline.duration_s, t));

  // People dots (and faint trails up to t) on the plan.
  const people = tracksAtTime(m, state.t);
  const group = document.getElementById("indoor-people");
  if (group) {
    group.innerHTML = "";
    for (const track of m.tracks) {
      const trail = track.points.filter((p) => p.t <= state.t);
      if (trail.length > 1) {
        svgEl("polyline", {
          points: trail.map((p) => `${p.x},${p.y}`).join(" "),
          fill: "none", stroke: "rgba(47,214,143,0.35)", "stroke-width": 0.1,
        }, group);
      }
    }
    for (const p of people) {
      const g = svgEl("g", { class: "indoor-person-dot", "data-track": p.track_id }, group);
      svgEl("circle", { cx: p.x, cy: p.y, r: 0.42, class: "indoor-person" }, g);
      svgEl("circle", { cx: p.x, cy: p.y, r: 0.16, class: "indoor-person-core", stroke: "none" }, g);
    }
  }

  // Clock + scrubber.
  document.getElementById("indoor-clock").textContent =
    `${fmtClock(m, state.t)} · T+${Math.round(state.t / 60)}m / ${Math.round(m.timeline.duration_s / 60)}m`;
  const scrub = document.getElementById("indoor-scrub");
  if (scrub && document.activeElement !== scrub) scrub.value = String(state.t);

  // Headcount + per-zone badges (unmeasured stays null -> "Not measured").
  document.getElementById("indoor-headcount").textContent = String(totalHeadcountAt(m, state.t));
  for (const zone of m.zones) {
    const count = zoneCountAt(m, zone.id, state.t);
    document.querySelectorAll(`[data-zone-count="${CSS.escape(zone.id)}"]`).forEach((el) => {
      el.textContent = count == null ? "Not measured" : String(count);
    });
    document.querySelectorAll(`[data-stat-count="${CSS.escape(zone.id)}"]`).forEach((el) => {
      el.textContent = count == null ? "—" : String(count);
    });
  }

  // Camera counts (plan rail + live wall tiles).
  const perCam = camerasInCone(m, people);
  for (const cam of m.cameras) {
    const n = perCam.get(cam.id) || 0;
    document.querySelectorAll(`[data-cam-count="${CSS.escape(cam.id)}"]`).forEach((el) => { el.textContent = String(n); });
    document.querySelectorAll(`[data-tile-count="${CSS.escape(cam.id)}"]`).forEach((el) => { el.textContent = `${n} in view`; });
  }

  const sel = document.getElementById("indoor-selected");
  if (sel) {
    const zone = m.zoneById.get(state.selectedZoneId);
    const cam = m.cameraById.get(state.selectedCamId);
    sel.textContent = [zone ? `Zone: ${zone.name}` : "", cam ? `Camera: ${cam.name}` : ""].filter(Boolean).join(" · ") || "Whole floor";
  }
}

/* ------------------------------------------------------------------ search + report */

function runSearch(query) {
  const m = state.model;
  const box = document.getElementById("indoor-search-results");
  if (!m || !box) return;
  const results = searchFootage(m, query, 4);
  if (!results.length) {
    box.innerHTML = `<div class="indoor-note">No replay moments match “${escapeHtml(query)}”. Try “person in red jacket”.</div>`;
    return;
  }
  box.innerHTML = results.map((r) => {
    const cam = m.cameraById.get(r.camera_id)?.name || r.camera_id || "—";
    const zone = m.zoneById.get(r.zone_id)?.name || "—";
    return `<button type="button" class="indoor-result" data-result-track="${escapeHtml(r.track_id || "")}" data-result-t="${r.t}">
      <span class="thumb-blur" aria-hidden="true"></span>
      <span><span class="desc">${escapeHtml(r.description || r.label)}</span>
      <span class="meta" style="display:block">${escapeHtml(cam)} · ${escapeHtml(zone)} · ${fmtClock(m, r.t)}</span></span>
      <span class="score">${r.score.toFixed(2)}</span>
    </button>`;
  }).join("");
  box.querySelectorAll("[data-result-t]").forEach((b) => b.addEventListener("click", () => {
    setPlaying(false);
    renderAt(Number(b.dataset.resultT));
  }));
}

function renderReport() {
  const m = state.model;
  const box = document.getElementById("indoor-report");
  const report = m.opsReport15m || buildOpsReport15m(m, state.t);
  const rows = (report.zones || []).map((z) => {
    if (z.peak == null || z.note === "Not measured") {
      return `<div class="indoor-report-row"><span>${escapeHtml(z.name)}</span><span class="indoor-not-measured">Not measured</span></div>`;
    }
    return `<div class="indoor-report-row"><span>${escapeHtml(z.name)}</span><span class="vals">peak ${z.peak} · avg ${z.mean ?? "—"}</span></div>`;
  }).join("");
  const highlights = (report.highlights || []).map((h) => `<div class="indoor-report-row"><span class="muted">${escapeHtml(h)}</span></div>`).join("");
  box.innerHTML = `
    <h4>Operations report — last 15 minutes</h4>
    <div class="window">${escapeHtml(report.window_label || "")} · ${escapeHtml(report.generated_from || (m.synthetic ? "synthetic demo replay" : "indoor replay"))}</div>
    ${rows}${highlights}`;
}

/* ------------------------------------------------------------------ playback + mode */

function setPlaying(on) {
  state.playing = !!on;
  const btn = document.getElementById("indoor-play");
  if (btn) {
    btn.textContent = on ? "❚❚ Pause" : "▶ Play 1×";
    btn.setAttribute("aria-pressed", String(on));
  }
  if (on) {
    state.timer = setInterval(() => {
      const next = state.t + PLAY_STEP_S;
      if (next >= state.model.timeline.duration_s) {
        renderAt(state.model.timeline.duration_s);
        setPlaying(false);
      } else {
        renderAt(next);
      }
    }, 100);
  } else {
    clearInterval(state.timer);
    state.timer = null;
  }
}

function setView(view) {
  state.view = view;
  const planBtn = document.getElementById("indoor-view-plan");
  const wallBtn = document.getElementById("indoor-view-wall");
  planBtn.classList.toggle("is-active", view === "plan");
  wallBtn.classList.toggle("is-active", view === "wall");
  planBtn.setAttribute("aria-pressed", String(view === "plan"));
  wallBtn.setAttribute("aria-pressed", String(view === "wall"));
  document.getElementById("indoor-plan-wrap").classList.toggle("is-hidden", view !== "plan");
  document.getElementById("indoor-wall").classList.toggle("is-hidden", view !== "wall");
}

export function setSecurityMode(on) {
  document.body.dataset.mode = on ? "security" : "ops";
  document.getElementById("indoor-panel")?.classList.toggle("is-hidden", !on);
  const ops = document.getElementById("mode-ops");
  const sec = document.getElementById("mode-security");
  ops?.classList.toggle("is-active", !on);
  sec?.classList.toggle("is-active", on);
  ops?.setAttribute("aria-pressed", String(!on));
  sec?.setAttribute("aria-pressed", String(on));
  if (on) ensureLoaded();
  else setPlaying(false);
}

export function initIndoor() {
  document.body.dataset.mode = "ops";
  document.getElementById("mode-ops")?.addEventListener("click", () => setSecurityMode(false));
  document.getElementById("mode-security")?.addEventListener("click", () => setSecurityMode(true));
  document.getElementById("indoor-view-plan")?.addEventListener("click", () => setView("plan"));
  document.getElementById("indoor-view-wall")?.addEventListener("click", () => setView("wall"));
  document.getElementById("indoor-play")?.addEventListener("click", () => {
    if (!state.model) return;
    if (!state.playing && state.t >= state.model.timeline.duration_s) renderAt(0);
    setPlaying(!state.playing);
  });
  document.getElementById("indoor-reset")?.addEventListener("click", () => {
    setPlaying(false);
    renderAt(0);
  });
  document.getElementById("indoor-scrub")?.addEventListener("input", (e) => renderAt(Number(e.target.value)));
  document.getElementById("indoor-search-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    runSearch(document.getElementById("indoor-search-input").value);
  });
  document.getElementById("indoor-report-btn")?.addEventListener("click", () => {
    if (!state.model) return;
    const box = document.getElementById("indoor-report");
    const show = box.classList.contains("is-hidden");
    if (show) renderReport();
    box.classList.toggle("is-hidden", !show);
    document.getElementById("indoor-report-btn").setAttribute("aria-expanded", String(show));
  });
  document.getElementById("indoor-plan")?.addEventListener("click", (e) => {
    const zoneEl = e.target.closest?.("[data-zone-shape]");
    const camEl = e.target.closest?.("[data-cam-shape]");
    if (camEl) selectCamera(camEl.dataset.camShape);
    else if (zoneEl) {
      state.selectedZoneId = state.selectedZoneId === zoneEl.dataset.zoneShape ? null : zoneEl.dataset.zoneShape;
      renderZoneList();
      renderPlanStatic();
      renderAt(state.t);
    }
  });
  document.addEventListener("keydown", (e) => {
    if (document.body.dataset.mode !== "security" || !state.model) return;
    const tag = (e.target?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    if (e.code === "Space") {
      e.preventDefault();
      setPlaying(!state.playing);
    }
  });
}
