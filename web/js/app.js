// Overlook UI controller: four zoom levels with progressive disclosure.
//   1 World   — globe, city beacons with honest status counts
//   2 City    — camera status dots, FOV cones, search + filters
//   3 Camera  — lock-on panel: live feed & detections, plus history & rules
//   4 Target  — cross-camera trail on the map + handoff timeline
import { api } from "./api.js";
import { AlertFeed } from "./alerts.js";
import { RadarMap } from "./map.js";
import { deleteRuleOptimistic, withoutPending } from "./rules_store.js";
import { CameraViewer, shortTrackId } from "./viewer.js";
import { initIndoor } from "./indoor.js";
import { TrackSocket } from "./ws.js";
import {
  $, classGroup, cropUrl, escapeHtml, fmtTime, relativeAge, sourcePill, sparkline,
  statusPill, toast,
} from "./ui.js";

const state = {
  level: 1,
  overview: null,
  catalogInfo: null,
  clusters: [],
  cluster: null,
  clusterMeta: null,
  cameras: [],
  cameraById: new Map(),
  tracks: [],
  trajectories: [],
  anomalies: null,
  crowdByCam: new Map(),
  cameraId: null,
  target: null,
  rightView: null, // "search" | "radar" | "camera" | "target"
  scope: "city",
  classFilter: "any",
  searchWindow: "all",
  searchMode: "all",
  lastQuery: "",
  lastSearch: null,
  radarOn: false,
  alerts: null,
  byo: [],
  pendingDeletes: new Set(),
  showOffline: false,
  lastMessageAt: 0,
  loadToken: 0,
  mapReady: false,
  cameraTotal: null,
  tripwireCount: 0,
  lastDetect: null,
  palette: { open: false, active: 0, items: [] },
};
window.__overlookState = state;

// City camera paging: the largest regional cluster is ~3.7k cameras. The first
// page paints immediately; later pages stream in until the cap, which keeps one
// MapLibre GeoJSON rebuild well under a second.
const CLUSTER_PAGE = 1000;
const CLUSTER_MAX_CAMERAS = 5000;

let viewer = null;
let timelineCache = null;
let drawerRuleSig = null;

const radar = new RadarMap("map", {
  onReady: () => {
    state.mapReady = true;
    paintMap();
  },
  onClusterClick: (id) => openCity(id),
  onCameraClick: (id) => openCamera(id),
  onTrackClick: (id) => openTrack(id),
  onTrajectoryClick: (id) => {
    const t = state.trajectories.find((x) => x.entity_id === id || x.trajectory_id === id);
    if (t) openTrajectory(t);
  },
  onByoClick: (id) => {
    const cam = state.byo.find((c) => c.id === id);
    if (cam) toast(`${cam.name} · pending — not ingested yet`);
  },
});

const socket = new TrackSocket(
  (snap) => {
    state.lastMessageAt = Date.now();
    applySnapshot(snap);
  },
  (status) => setConn(status),
);

const alertFeed = new AlertFeed({
  onSnapshot: (payload, fresh) => applyAlerts(payload, fresh),
});

/* ------------------------------------------------------------------ level + chrome */

function setLevel(level) {
  state.level = level;
  document.body.dataset.level = String(level);
}

function syncViewButtons() {
  $("btn-radar")?.classList.toggle("is-active", state.rightView === "radar");
  $("btn-tripwires")?.classList.toggle("is-active", !$("rules-drawer").classList.contains("is-hidden"));
  $("btn-offline")?.setAttribute("aria-pressed", String(!!state.showOffline));
}

function clusterLabel(c) {
  const name = String(c.name || c.id).split(" / ")[0];
  return c.city && !name.startsWith(c.city) ? `${c.city} — ${name}` : name;
}

function updateStatusPill() {
  const cams = state.cameraTotal;
  const camEl = $("status-cams");
  const twEl = $("status-tripwires");
  if (camEl) camEl.textContent = cams ? Number(cams).toLocaleString("en-US") : "—";
  if (twEl) twEl.textContent = String(state.tripwireCount || 0);
  const input = $("search-input");
  if (input && cams) {
    input.placeholder = `Search ${Number(cams).toLocaleString("en-US")} cameras, cities, or actions...`;
  }
  const pill = $("status-pill");
  if (pill && cams) {
    pill.title = `${Number(cams).toLocaleString("en-US")} cameras served by the API · click to manage tripwires`;
  }
}

function setConn() {
  // Connection chrome is intentionally quiet: no dot, no label.
}

function lastAvailableText(cam) {
  const ts = Number(cam?.last_available_at);
  if (!cam?.last_available_at || !Number.isFinite(ts) || ts <= 0) return "Last available: never fetched yet";
  const age = relativeAge(Date.now() / 1000 - ts);
  return `Last available: ${fmtTime(ts)}${age ? ` (${age})` : ""}`;
}

function setExpanded(on) {
  document.body.classList.toggle("feed-expanded", !!on);
  const b = $("feed-expand");
  if (b) {
    b.setAttribute("aria-pressed", String(!!on));
    b.textContent = on ? "Smaller view" : "Larger view";
  }
  radar.map?.resize();
}

function showRight(view, { title, sub = "", pill = "" }) {
  state.rightView = view;
  radar.rightPanel = true;
  $("right-card").classList.remove("is-hidden");
  $("right-title").textContent = title;
  $("right-sub").textContent = sub;
  const p = $("right-pill");
  const tmp = document.createElement("div");
  tmp.innerHTML = pill;
  const src = tmp.firstElementChild;
  p.className = src ? src.className : "pill";
  p.textContent = src ? src.textContent : "";
  syncViewButtons();
  return $("right-body");
}

function hideRight() {
  state.rightView = null;
  radar.rightPanel = false;
  document.body.classList.remove("feed-expanded");
  $("right-card").classList.add("is-hidden");
  viewer?.stop();
  syncViewButtons();
}

/* ------------------------------------------------------------------ level 1: world */

async function loadOverview() {
  try {
    const data = await api.overview();
    state.overview = data;
    state.clusters = data.clusters || [];
    radar.setClusters(state.clusters);
    renderCityList();
  } catch (err) {
    toast(`overview failed: ${err.message}`);
  }
}

function renderCityList() {
  const o = state.overview;
  if (o) {
    const served = Object.values(o.status_counts || {}).reduce((a, n) => a + (Number(n) || 0), 0);
    // The pill states what the API can serve right now, not the raw file size.
    state.cameraTotal = Number(o.camera_total ?? served);
    state.catalogInfo = o.catalog || null;
  }
  updateStatusPill();
}

function openWorld() {
  state.loadToken++;
  state.cluster = null;
  state.clusterMeta = null;
  state.cameraId = null;
  state.target = null;
  socket.close();
  hideRight();
  setLevel(1);
  radar.setCameras([]);
  radar.updateTracks([]);
  radar.drawLinks([]);
  radar.drawTrajectories([]);
  radar.clearTrace();
  radar.highlightSearch([]);
  radar.flyWorld();
  document.title = "Overlook";
  renderCityList();
  syncViewButtons();
  loadOverview();
}

/* ------------------------------------------------------------------ level 2: city */

async function openCity(id) {
  const token = ++state.loadToken;
  state.cluster = id;
  state.cameraId = null;
  state.target = null;
  hideRight();
  radar.clearTrace();
  radar.highlightSearch([]);
  const meta = state.clusters.find((c) => c.id === id);
  if (meta) {
    state.clusterMeta = meta;
    radar.flyCluster(meta);
  }
  setLevel(2);
  const cityName = meta ? clusterLabel(meta) : id;
  document.title = `${cityName} · Overlook`;
  try {
    // Large catalogue cities (3.6k+ cameras) page: first page paints, the rest
    // stream in one page at a time and repaint the map as they arrive.
    const snapPromise = api.tracks(id);
    const first = await api.cluster(id, { limit: CLUSTER_PAGE });
    if (token !== state.loadToken) return;
    state.clusterMeta = { ...meta, ...first };
    state.cameras = first.cameras || [];
    state.cameraById = new Map(state.cameras.map((c) => [c.id, c]));
    state.crowdByCam = new Map();
    const snap = await snapPromise;
    if (token !== state.loadToken) return;
    state.trajectories = snap.trajectories || [];
    radar.fitCluster(state.cameras, state.clusterMeta);
    applySnapshot(snap);
    paintMap();
    socket.connect(id);
    document.body.dataset.clusterReady = id;
    document.body.dataset.clusterLoaded = String(state.cameras.length);
    loadRemainingCameras(id, token, first);
    // Secondary payloads (crowd sparklines, trajectories, anomalies) enrich
    // the list but must not hold up first paint — in big catalogues they are
    // the slowest leg and left the list blank at "loading…" for seconds.
    Promise.all([
      api.crowd(id).catch(() => null),
      api.trajectories(id).catch(() => null),
      api.anomalies(id).catch(() => null),
    ]).then(([crowd, traj, anomalies]) => {
      if (token !== state.loadToken) return;
      state.crowdByCam = new Map((crowd?.cameras || []).map((r) => [r.camera_id, r]));
      if (traj?.trajectories) state.trajectories = traj.trajectories;
      state.anomalies = anomalies;
      paintMap();
      if (state.radarOn) openRadar();
      else if (state.lastQuery && state.scope === "city") runSearch(state.lastQuery);
    });
  } catch (err) {
    toast(`Could not load this city: ${err.message}`);
  }
}

async function loadRemainingCameras(id, token, firstPage) {
  let next = firstPage?.next_offset;
  while (next != null && state.cameras.length < CLUSTER_MAX_CAMERAS) {
    let page;
    try {
      page = await api.cluster(id, { limit: CLUSTER_PAGE, offset: next });
    } catch (err) {
      toast(`Stopped loading ${id} at ${state.cameras.length} cameras: ${err.message}`);
      break;
    }
    if (token !== state.loadToken || state.cluster !== id) return;
    const known = new Set(state.cameras.map((c) => c.id));
    const extra = (page.cameras || []).filter((c) => !known.has(c.id));
    if (!extra.length) break;
    state.cameras = state.cameras.concat(extra);
    state.cameraById = new Map(state.cameras.map((c) => [c.id, c]));
    next = page.next_offset;
    document.body.dataset.clusterLoaded = String(state.cameras.length);
    paintMap();
  }
  // Frame the complete camera set once every page is in, not a single page's
  // worth: a freeway cluster spans far more than its first 1,000 rows.
  if (token === state.loadToken && state.cluster === id) radar.fitCluster(state.cameras);
}

function backToCity() {
  state.cameraId = null;
  state.target = null;
  hideRight();
  radar.clearTrace();
  radar.setCameras(state.cameras, null);
  setLevel(2);
  paintMap();
  if (state.clusterMeta) {
    radar.fitCluster(state.cameras, state.clusterMeta);
    document.title = `${clusterLabel(state.clusterMeta)} · Overlook`;
  }
}

function liveCountByCamera() {
  const m = new Map();
  for (const t of state.tracks) if (t.source === "live" && t.active) m.set(t.camera_id, (m.get(t.camera_id) || 0) + 1);
  return m;
}

function applySnapshot(snap) {
  if (!state.cluster) return;
  state.tracks = snap.tracks || [];
  state.lastSnapLinks = snap.links || [];
  if (snap.cameras?.length) {
    state.cameras = snap.cameras;
    state.cameraById = new Map(state.cameras.map((c) => [c.id, c]));
  }
  if (snap.trajectories) state.trajectories = snap.trajectories;
  paintMap();
  if (state.rightView === "camera") refreshCameraLive();
}

function paintMap() {
  if (!state.mapReady) return;
  // Cluster beacons belong to the world view only; inside a city the camera
  // dots and their fitted bounds are the story.
  radar.setClusters(state.cluster ? [] : state.clusters);
  radar.setByo(state.byo);
  radar.setShowOffline(state.showOffline);
  if (!state.cluster) return;
  radar.setCameras(state.cameras, state.cameraId);
  radar.setActivity(liveCountByCamera());
  radar.updateTracks(filteredTracks());
  radar.drawLinks(state.lastSnapLinks || []);
  radar.drawTrajectories(state.trajectories);
}

function filteredTracks() {
  return state.tracks.filter((t) => {
    if (state.classFilter !== "any" && classGroup(t.class_name) !== state.classFilter) return false;
    if (state.searchMode === "live" && t.source !== "live") return false;
    if (state.searchMode === "historical" && t.source === "live") return false;
    return true;
  });
}

/* ------------------------------------------------------------------ level 3: camera lock-on */

function cameraTracks(id) {
  return state.tracks.filter((t) => t.camera_id === id && (t.source === "live" || t.active));
}

async function openCamera(id) {
  const cam = state.cameraById.get(id);
  if (!cam) return;
  state.cameraId = id;
  state.target = null;
  state.lastDetect = null;
  timelineCache = null;
  radar.clearTrace();
  setLevel(3);
  radar.setCameras(state.cameras, id);
  paintMap();
  const sub = [cam.operator || "public feed", cam.resolution].filter(Boolean).join(" · ");
  const body = showRight("camera", { title: cam.name, sub, pill: statusPill(cam.status) });
  body.innerHTML = "";
  body.appendChild($("tpl-camera").content.cloneNode(true));
  setExpanded(false);
  viewer?.stop();
  viewer = new CameraViewer({
    img: $("feed-img"),
    canvas: $("feed-canvas"),
    empty: $("feed-empty"),
    onFrame: ({ ok, lastAvailableAt }) => paintFeedSource(ok, lastAvailableAt),
  });
  viewer.setCamera(cam, cameraTracks(id));
  // Snapshot feeds refresh server-side at the operator cadence (cached); the
  // viewer just re-asks. Live overlay cameras poll fast, snapshots slower.
  viewer.start(cam.live_overlay ? 1500 : cam.snapshot_only ? 5000 : cam.status === "live" ? 3000 : 4000);
  $("feed-overlay").addEventListener("change", (e) => viewer.setOverlay(e.target.checked));
  $("feed-expand").addEventListener("click", () => setExpanded(!document.body.classList.contains("feed-expanded")));
  $("cam-details").addEventListener("toggle", (e) => { if (e.target.open) renderDetails(); });
  $("act-detect").addEventListener("click", detectCamera);
  $("act-track").addEventListener("click", trackAcrossCameras);
  $("act-tripwire").addEventListener("click", openDrawer);
  $("act-cli").addEventListener("click", copyCli);
  paintFeedSource(false, cam.last_available_at);
  paintDetailsSummary(cam);
  if (cam.has_coordinates === false || !Number.isFinite(cam.lat) || !Number.isFinite(cam.lon)) {
    toast(`${cam.name} has no coordinates — searchable, not mappable.`);
  } else {
    radar.flyTo(cam.lat, cam.lon, 17.3);
  }
}

function paintDetailsSummary(cam) {
  const el = $("details-sub");
  if (!el || !cam) return;
  const bits = [cam.status_label, cam.resolution, cam.fps ? `${cam.fps} fps` : ""].filter(Boolean);
  el.textContent = bits.join(" · ");
}

function renderDetails() {
  renderInfoPane();
  renderHistoryPane();
}

async function detectCamera() {
  const cam = state.cameraById.get(state.cameraId);
  if (!cam) return;
  toast(`reading detections on ${cam.name}…`, 1400);
  try {
    const data = await api.cameraTelemetry(cam.id);
    if (state.cameraId !== cam.id) return;
    state.lastDetect = data;
    const n = (data.detections || []).length;
    const details = $("cam-details");
    if (details) details.open = true;
    renderDetails();
    toast(n ? `${n} active detection${n === 1 ? "" : "s"} in frame` : "No active detection in frame right now");
  } catch (err) {
    toast(`detect failed: ${err.message}`);
  }
}

async function trackAcrossCameras() {
  const cam = state.cameraById.get(state.cameraId);
  if (!cam) return;
  let trails = state.trajectories;
  try {
    const data = await api.trajectories(state.cluster);
    trails = data.trajectories || trails;
    state.trajectories = trails;
    paintMap();
  } catch (err) { /* keep the cached trails */ }
  const traj = (trails || []).find((t) => (t.nodes || []).some((n) => n.camera_id === cam.id));
  if (traj) return openTrajectory(traj);
  toast("No cross-camera trail passes through this camera yet.");
}

async function copyCli() {
  const cam = state.cameraById.get(state.cameraId);
  if (!cam) return;
  const cmd = `overlook snapshot camera ${cam.id} --out frame.jpg`;
  try {
    await navigator.clipboard.writeText(cmd);
    toast(`Copied: ${cmd}`, 4200);
  } catch (err) {
    toast(cmd, 6000);
  }
}

function sourceLinkHtml(cam) {
  if (!cam?.source_url) return escapeHtml(cam?.source_label || cam?.operator || "Public feed");
  return `<a href="${escapeHtml(cam.source_url)}" target="_blank" rel="noopener">${escapeHtml(cam.source_label || cam.operator || "Source")} ↗</a>`;
}

function paintFeedSource(ok, lastAvailableAt = null) {
  const cam = state.cameraById.get(state.cameraId);
  const el = $("feed-source");
  const link = $("feed-source-link");
  if (!cam || !el) return;
  if (link) {
    if (cam.source_url) {
      link.href = cam.source_url;
      link.textContent = `${cam.source_label || cam.operator || "Source"} ↗`;
      link.classList.remove("is-hidden");
    } else {
      link.classList.add("is-hidden");
    }
  }
  const view = { ...cam, last_available_at: cam.last_available_at ?? lastAvailableAt };
  if (!ok) {
    el.textContent = lastAvailableText(view);
    const empty = $("feed-empty");
    if (empty) empty.textContent = `No fresh frame right now. ${lastAvailableText(view)}`;
  } else if (viewer?.index != null) {
    el.textContent = `archive frame #${viewer.index + 1} · ${lastAvailableText(view)}`;
  } else if (cam.status === "live") {
    el.textContent = `live snapshot · ${relativeAge(cam.last_frame_age_s) || "now"}`;
  } else {
    el.textContent = `archive sample · ${lastAvailableText(view)}`;
  }
}

function renderHistoryPane() {
  renderTimePane();
  renderRulesPane();
  renderPulsePane();
}

function refreshCameraLive() {
  const cam = state.cameraById.get(state.cameraId);
  if (!cam || !viewer) return;
  viewer.setCamera(cam, cameraTracks(cam.id));
  const pill = $("right-pill");
  if (pill) { pill.className = `pill s-${cam.status}`; pill.textContent = cam.status.toUpperCase(); }
  paintDetailsSummary(cam);
  if ($("cam-details")?.open) renderInfoPane();
}

function renderInfoPane() {
  const pane = $("pane-info");
  const cam = state.cameraById.get(state.cameraId);
  if (!pane || !cam) return;
  const tracks = cameraTracks(cam.id);
  const tele = state.lastDetect?.camera?.id === cam.id ? state.lastDetect : null;
  const live = tele
    ? (tele.detections || []).map((d) => ({
      id: d.track_id, class_name: d.class_name, confidence: d.confidence,
      source: d.source === "live" ? "live" : "archive",
    }))
    : tracks.filter((t) => t.source === "live");
  const replay = tracks.filter((t) => t.source !== "live");
  const crowd = state.crowdByCam.get(cam.id);
  const links = (state.lastSnapLinks || []).filter((l) => (l.cameras || []).includes(cam.id));
  const det = (list) => list.slice(0, 12).map((t) => `
    <button class="det det-btn" type="button" data-track="${escapeHtml(t.id)}">
      <i class="dot s-${t.source === "live" ? "live" : "archive"}"></i>
      <span class="grow">${escapeHtml(t.class_name)} <span class="muted mono">#${escapeHtml(shortTrackId(t.id))}</span></span>
      <span class="mono muted">${Math.round((t.confidence || 0) * 100)}%</span>
    </button>`).join("");
  pane.innerHTML = `
    <div class="kv">
      <div><label>Status</label><span>${escapeHtml(cam.status_label)}</span></div>
      <div><label>Last available</label><span>${escapeHtml(lastAvailableText(cam).replace("Last available: ", ""))}</span></div>
      <div><label>Source</label><span>${sourceLinkHtml(cam)}</span></div>
      <div><label>Resolution · fps</label><span>${escapeHtml(cam.resolution || "—")} · ${escapeHtml(cam.fps ?? "—")}</span></div>
      <div><label>Live detections now</label><span>${tele ? live.length : (crowd?.live?.total ?? live.length)}</span></div>
      <div><label>Archive sightings</label><span>${crowd?.history?.total ?? "—"}</span></div>
    </div>
    <h3>Live detections</h3>
    ${live.length ? det(live) : `<div class="empty">No live detections on this camera right now. ${cam.status === "live" ? "The feed is live; the detector has nothing in frame." : "This feed is not being processed live, so no detections are shown as live."}</div>`}
    ${replay.length ? `<h3>Archive replay <span class="muted">(${replay.length})</span></h3>${det(replay)}` : ""}
    <h3>Cross-camera links</h3>
    ${links.length ? links.slice(0, 6).map((l) => `
      <div class="det"><i class="dot s-${l.source === "live" ? "live" : "archive"}"></i>
      <span class="grow">${escapeHtml((l.cameras || []).join(" → "))}</span>
      <span class="mono muted">${Number(l.distance_m || 0).toFixed(0)} m · ${Number(l.travel_s || l.dt_s || 0).toFixed(1)} s</span></div>`).join("")
      : `<div class="empty">No linked sightings for this camera yet.</div>`}`;
  pane.querySelectorAll("[data-track]").forEach((b) => b.addEventListener("click", () => openTrack(b.dataset.track)));
}

async function renderTimePane() {
  const pane = $("history-time");
  const id = state.cameraId;
  if (!pane || !id) return;
  if (!timelineCache || timelineCache.camera_id !== id) {
    pane.innerHTML = `<div class="note">Loading sightings…</div>`;
    try {
      const [tl, tel] = await Promise.all([api.timeline(id), api.cameraTelemetry(id).catch(() => null)]);
      timelineCache = { ...tl, frame: tel?.frame || null };
    } catch (err) {
      pane.innerHTML = `<div class="empty">Timeline unavailable: ${escapeHtml(err.message)}</div>`;
      return;
    }
    if (state.cameraId !== id) return;
  }
  const tl = timelineCache;
  const frames = tl.frame && tl.frame.source !== "live" ? tl.frame.count || 0 : 0;
  const items = tl.items.filter((i) => state.classFilter === "any" || classGroup(i.class_name) === state.classFilter);
  const bins = 24;
  const hist = new Array(bins).fill(0);
  if (tl.start != null && tl.end != null) {
    const span = Math.max(1, tl.end - tl.start);
    for (const i of items) hist[Math.min(bins - 1, Math.floor(((i.started_at - tl.start) / span) * bins))] += 1;
  }
  const hmax = Math.max(1, ...hist);
  pane.innerHTML = `
    <h3>Past sightings</h3>
    <p class="note">Every past sighting this camera recorded, newest first. Click one to lock onto it.</p>
    ${frames > 1 ? `
      <div class="strip-head"><span>Archive frames</span><span class="mono" id="scrub-label">following latest</span></div>
      <input class="scrub" id="scrub" type="range" min="0" max="${frames}" value="${frames}" aria-label="Scrub archive frames" />` : ""}
    <div class="strip-head"><span>${tl.count} sightings</span><span class="mono">${escapeHtml(fmtTime(tl.start))} → ${escapeHtml(fmtTime(tl.end, false))}</span></div>
    ${items.length ? `
      <div class="hist">${hist.map((v) => `<i style="height:${Math.round((v / hmax) * 100)}%"></i>`).join("")}</div>
      <div class="strip">${items.map((i) => `
        <button class="sighting" type="button" data-track="${escapeHtml(i.track_id)}">
          <img loading="lazy" src="${escapeHtml(cropUrl(i.crop, null))}" alt="${escapeHtml(i.class_name)}" onerror="this.style.visibility='hidden'" />
          <div>${escapeHtml(i.class_name)}<div class="t">${escapeHtml(fmtTime(i.started_at, false))}</div></div>
        </button>`).join("")}</div>`
      : `<div class="empty">No processed sightings for this camera${state.classFilter !== "any" ? " with this class filter" : ""}. Sightings appear here once the pipeline has run on this feed.</div>`}`;
  pane.querySelectorAll("[data-track]").forEach((b) => b.addEventListener("click", () => openTrack(b.dataset.track)));
  const scrub = $("scrub");
  scrub?.addEventListener("input", () => {
    const v = Number(scrub.value);
    const follow = v >= frames;
    viewer.pinIndex(follow ? null : v);
    $("scrub-label").textContent = follow ? "following latest" : `frame ${v + 1} / ${frames}`;
  });
}

/* tripwire builder */
const RULE_TEMPLATES = {
  crowd_threshold: { label: "Crowd above", help: (r) => `Fire when <b>${r.threshold}+</b> live ${r.class_name === "any" ? "objects" : r.class_name + "s"} are in view` },
  dwell: { label: "Lingers longer than", help: (r) => `Fire when a live ${r.class_name === "any" ? "object" : r.class_name} stays <b>${r.threshold}s+</b>` },
  query_match: { label: "Matches description", help: (r) => `Fire when a live detection matches <b>“${escapeHtml(r.query || "…")}”</b>` },
};

function ruleFormHtml(cameraId) {
  return `
    <form class="form" id="rule-form">
      <label class="field full">Name<input id="rf-name" value="${cameraId ? "Camera watch" : "City watch"}" maxlength="60" /></label>
      <label class="field">When<select id="rf-type">${Object.entries(RULE_TEMPLATES).map(([k, v]) => `<option value="${k}">${v.label}</option>`).join("")}</select></label>
      <label class="field">Class<select id="rf-class"><option value="any">Anything</option><option value="person">Person</option><option value="vehicle">Vehicle</option></select></label>
      <label class="field" id="rf-threshold-wrap">Threshold<input id="rf-threshold" type="number" min="1" value="5" /></label>
      <label class="field">Camera<select id="rf-camera"><option value="all">All cameras</option>${state.cameras.map((c) => `<option value="${escapeHtml(c.id)}" ${c.id === cameraId ? "selected" : ""}>${escapeHtml(c.name)}</option>`).join("")}</select></label>
      <label class="field full is-hidden" id="rf-query-wrap">Description<input id="rf-query" placeholder="fire truck, person in red jacket" /></label>
      <div class="preview" id="rf-preview"></div>
      <div class="full" style="display:flex;justify-content:flex-end"><button class="btn btn-primary" type="submit">Arm tripwire</button></div>
    </form>`;
}

function bindRuleForm(root) {
  const read = () => ({
    name: root.querySelector("#rf-name").value.trim() || "Tripwire",
    type: root.querySelector("#rf-type").value,
    class_name: root.querySelector("#rf-class").value,
    threshold: Math.max(1, Number(root.querySelector("#rf-threshold").value || 1)),
    camera_id: root.querySelector("#rf-camera").value,
    query: root.querySelector("#rf-query").value.trim() || null,
  });
  const preview = () => {
    const r = read();
    root.querySelector("#rf-query-wrap").classList.toggle("is-hidden", r.type !== "query_match");
    root.querySelector("#rf-threshold-wrap").classList.toggle("is-hidden", r.type === "query_match");
    const cam = r.camera_id === "all" ? "any camera in the city" : state.cameraById.get(r.camera_id)?.name || r.camera_id;
    root.querySelector("#rf-preview").innerHTML = `${RULE_TEMPLATES[r.type].help(r)} on <b>${escapeHtml(cam)}</b>.`;
  };
  root.querySelector("#rule-form").addEventListener("input", preview);
  root.querySelector("#rule-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = read();
    if (r.type === "query_match" && !r.query) return toast("add a description to match");
    try {
      await api.alertCreate(r);
      await refreshAlerts();
      toast("tripwire armed");
      if (state.rightView === "camera") renderRulesPane();
    } catch (err) {
      toast(`could not arm: ${err.message}`);
    }
  });
  preview();
}

function ruleClassLabel(class_name) {
  if (!class_name || class_name === "any") return "anything";
  if (class_name === "person") return "people";
  if (class_name === "vehicle") return "vehicles";
  return class_name;
}

function ruleSummary(r) {
  const camera = r.camera_id && r.camera_id !== "all"
    ? (state.cameraById.get(r.camera_id)?.name || r.camera_id)
    : "all cameras";
  if (r.type === "query_match") return `${camera} · matching “${r.query || "…"}”`;
  if (r.type === "dwell") return `${camera} · stays ${r.threshold}s or longer`;
  return `${camera} · ${r.threshold}+ ${ruleClassLabel(r.class_name)} in view`;
}

function ruleRows(rules) {
  if (!rules.length) {
    return `<div class="empty">No tripwires yet. Add one above to be alerted when something happens.</div>`;
  }
  return rules.map((r) => {
    const label = RULE_TEMPLATES[r.type]?.label || r.type.replace("_", " ");
    return `
    <div class="rule" data-rule="${escapeHtml(r.id)}">
      <div class="rule-top">
        <input type="checkbox" data-act="toggle" ${r.enabled ? "checked" : ""} aria-label="Turn this tripwire on" />
        <span class="grow">${escapeHtml(r.name)}</span>
        <span class="pill">${escapeHtml(label)}</span>
      </div>
      <div class="rule-sub">${escapeHtml(ruleSummary(r))}</div>
      <div class="rule-actions">
        <button class="btn btn-small" type="button" data-act="test">Test</button>
        <button class="btn btn-small btn-danger" type="button" data-act="delete">Delete</button>
      </div>
    </div>`;
  }).join("");
}

function rerenderRules() {
  updateStatusPill();
  if (!$("rules-drawer").classList.contains("is-hidden")) renderDrawer();
  if (state.rightView === "camera") renderRulesPane();
}

function bindRuleRows(root) {
  root.querySelectorAll("[data-rule]").forEach((row) => {
    const id = row.dataset.rule;
    row.querySelector('[data-act="toggle"]').addEventListener("change", async (e) => {
      try { await api.alertUpdate(id, { enabled: e.target.checked }); await refreshAlerts(); } catch (err) { toast(err.message); }
    });
    row.querySelector('[data-act="test"]').addEventListener("click", async () => {
      try { await api.alertTest(id); await refreshAlerts(); toast("test alert sent (marked as test)"); } catch (err) { toast(err.message); }
    });
    row.querySelector('[data-act="delete"]').addEventListener("click", async () => {
      // Remove the row and repaint before the request resolves; roll back only
      // when the API rejects, so the UI never waits for a websocket refresh.
      const deleted = await deleteRuleOptimistic({
        state, id, api, render: rerenderRules, notify: (msg) => toast(msg),
      });
      if (deleted) {
        toast("tripwire deleted");
        refreshAlerts();
      }
    });
  });
}

function renderRulesPane() {
  const pane = $("history-rules");
  if (!pane) return;
  const id = state.cameraId;
  const rules = (state.alerts?.rules || []).filter((r) => r.camera_id === id || r.camera_id === "all");
  pane.innerHTML = `<h3>Tripwires</h3><p class="note">Watch this camera live and alert you when something happens.</p>
    ${ruleFormHtml(id)}<div id="pane-rule-list">${ruleRows(rules)}</div>`;
  bindRuleForm(pane);
  bindRuleRows(pane);
}

function renderPulsePane() {
  const pane = $("history-pulse");
  const id = state.cameraId;
  if (!pane) return;
  const crowd = state.crowdByCam.get(id);
  const a = state.anomalies;
  const base = (a?.cameras || []).find((c) => c.camera_id === id);
  const flagged = (a?.anomalies || []).filter((x) => x.camera_id === id);
  pane.innerHTML = `
    <h3>Activity on this camera</h3>
    ${crowd ? `
      <div class="kv">
        <div><label>Live in view</label><span>${crowd.live?.total ?? 0}</span></div>
        <div><label>Archive total</label><span>${crowd.history?.total ?? 0}</span></div>
        <div><label>Trend</label><span>${sparkline(crowd.trend)} ${crowd.delta_pct != null ? `${crowd.delta_pct > 0 ? "+" : ""}${crowd.delta_pct}%` : ""}</span></div>
        <div><label>People / vehicles</label><span>${crowd.live?.persons ?? "—"} / ${crowd.live?.vehicles ?? "—"}</span></div>
      </div>` : `<div class="empty">No crowd counts for this camera yet.</div>`}
    <h3>What's normal here</h3>
    ${!a?.enabled ? `<div class="empty">The anomaly engine only learns from live detections. The live overlay is off, so there is no baseline for this camera — nothing is estimated from replay.</div>`
      : base ? `<div class="kv"><div><label>Mean</label><span>${Number(base.mean).toFixed(1)}</span></div><div><label>Std dev</label><span>${Number(base.std).toFixed(1)}</span></div><div><label>Samples</label><span>${base.samples}</span></div><div><label>Flag at</label><span>|z| ≥ ${a.z_threshold}</span></div></div>`
      : `<div class="empty">Warming up — needs ${a.min_samples} live samples before it can flag anything.</div>`}
    ${flagged.map((x) => anomalyRow(x)).join("")}`;
}

/* ------------------------------------------------------------------ level 4: target lock */

async function openTrack(trackId, fallback = null) {
  let detail = null;
  try {
    detail = await api.track(trackId);
  } catch (err) {
    if (!fallback) return toast(`track not found: ${err.message}`);
    detail = { id: trackId, ...fallback, path: [] };
  }
  const traj = state.trajectories.find((t) => t.entity_id === detail.entity_id);
  if (traj && (traj.nodes || []).length > 1) return openTrajectory(traj, detail);
  state.target = { label: `${detail.class_name} #${shortTrackId(detail.id)}`, entity_id: detail.entity_id };
  setLevel(4);
  const body = showRight("target", { title: `${detail.class_name} #${shortTrackId(detail.id)}`, sub: detail.camera_name || detail.camera_id, pill: sourcePill(detail.source) });
  const path = (detail.path || []).length ? detail.path : [{ camera_id: detail.camera_id, camera_name: detail.camera_name, lat: detail.lat, lon: detail.lon, duration: detail.duration, confidence: detail.confidence }];
  radar.drawTrace(path.flatMap((p) => [{ lat: p.lat, lon: p.lon }, { lat: p.last_lat, lon: p.last_lon }]));
  body.innerHTML = `
    <div class="match-crops"><img src="${escapeHtml(cropUrl(detail.crop, detail.camera_id))}" alt="crop" onerror="this.style.visibility='hidden'" /></div>
    <div class="kv">
      <div><label>Seen</label><span>${escapeHtml(detail.source === "live" ? relativeAge(detail.age_s) : fmtTime(detail.timestamp || detail.started_at))}</span></div>
      <div><label>Duration</label><span>${Number(detail.duration || 0).toFixed(1)} s</span></div>
      <div><label>Confidence</label><span>${Math.round((detail.confidence || 0) * 100)}%</span></div>
      <div><label>Entity</label><span>${escapeHtml(detail.entity_id || "—")}</span></div>
    </div>
    <h3>Handoff</h3>
    <div class="empty">Only seen on <b>${escapeHtml(detail.camera_name || detail.camera_id)}</b>. No matching sighting on an adjacent camera passed the travel-time and appearance gates.</div>
    <div style="margin-top:12px"><button class="btn" type="button" id="target-cam">Open camera</button></div>`;
  $("target-cam").addEventListener("click", () => openCamera(detail.camera_id));
}

function openTrajectory(traj, detail = null) {
  const nodes = traj.nodes || [];
  const handoffs = traj.handoffs || [];
  state.target = { label: `${traj.class_name || "object"} trail`, entity_id: traj.entity_id };
  if (!state.cameraId && nodes[0]) state.cameraId = nodes[0].camera_id;
  setLevel(4);
  const body = showRight("target", {
    title: `${traj.class_name || "Object"} across ${nodes.length} cameras`,
    sub: `${Number(traj.distance_m || 0).toFixed(0)} m · ${Number(traj.travel_s || 0).toFixed(1)} s · ${traj.match || "travel-time"}`,
    pill: sourcePill(traj.source),
  });
  radar.drawTrace(nodes.map((n) => ({ lat: n.enter_lat ?? n.lat, lon: n.enter_lon ?? n.lon })));
  const crops = nodes.map((n) => cropUrl(n.crop, null)).filter((c) => c);
  body.innerHTML = `
    ${traj.source !== "live" ? `<div class="banner">Archive trail from processed captures, not a live pursuit.</div>` : ""}
    ${crops.length ? `<h3>Matched crops</h3><div class="match-crops">${crops.map((c) => `<img src="${escapeHtml(c)}" alt="crop" onerror="this.style.visibility='hidden'" />`).join("")}</div>` : ""}
    <div class="kv">
      <div><label>Appearance</label><span>${escapeHtml(traj.appearance || "unavailable")}</span></div>
      <div><label>Mean speed</label><span>${traj.mean_speed_mps == null ? "—" : `${Number(traj.mean_speed_mps).toFixed(1)} m/s`}</span></div>
    </div>
    <h3>Handoff timeline</h3>
    <div class="timeline">${nodes.map((n, i) => {
      const h = handoffs[i - 1];
      return `<div class="stop">
        ${h ? `<div class="gap">+${Number(h.gap_s || 0).toFixed(1)} s · ${Number(h.distance_m || 0).toFixed(0)} m${h.appearance_score == null ? "" : ` · match ${Number(h.appearance_score).toFixed(2)}`}</div>` : ""}
        <div class="stop-row"><span class="grow"><div class="row-title">${escapeHtml(n.camera_name || n.camera_id)}</div>
        <div class="row-sub">${escapeHtml(fmtTime(n.enter_t ?? n.started_at ?? n.timestamp))}</div></span>
        <button class="btn btn-small" type="button" data-cam="${escapeHtml(n.camera_id)}">Open</button></div>
      </div>`;
    }).join("")}</div>
    ${detail ? `<p class="note">Locked from track #${escapeHtml(shortTrackId(detail.id))}.</p>` : ""}`;
  body.querySelectorAll("[data-cam]").forEach((b) => b.addEventListener("click", () => openCamera(b.dataset.cam)));
}

/* ------------------------------------------------------------------ search */

async function runSearch(q) {
  const query = (q || "").trim();
  if (query.length < 2) return;
  state.lastQuery = query;
  const scope = state.scope === "city" && state.cluster ? state.cluster : "all";
  const body = showRight("search", { title: `“${query}”`, sub: "searching…" });
  if (state.level < 2) setLevel(Math.max(state.level, 1));
  try {
    const data = await api.search(query, scope, 30, state.searchMode, state.searchWindow, "relevance");
    state.lastSearch = data;
    const results = (data.results || []).filter((r) => state.classFilter === "any" || classGroup(r.class_name) === state.classFilter);
    $("right-sub").textContent = `${results.length} matches · ${data.counts?.live ?? 0} live · ${scope === "all" ? "all cities" : "this city"} · ${data.took_ms ?? "--"} ms`;
    radar.highlightSearch(results);
    if (!results.length) {
      body.innerHTML = `<div class="empty">No ${state.searchMode === "live" ? "live " : ""}matches for <b>${escapeHtml(query)}</b>${state.classFilter !== "any" ? ` among ${state.classFilter}s` : ""}. Try a wider time window or “All”.</div>`;
      return;
    }
    body.innerHTML = results.map((r, i) => `
      <div class="result" data-i="${i}">
        <img class="thumb" loading="lazy" src="${escapeHtml(cropUrl(r.crop, r.camera_id))}" alt="" onerror="this.style.visibility='hidden'" />
        <span style="min-width:0"><div class="row-title">${escapeHtml(r.class_name)} ${sourcePill(r.source)}</div>
        <div class="row-sub">${escapeHtml(r.camera_name || r.camera_id)} · ${escapeHtml(r.source === "live" ? relativeAge(r.age_s) : fmtTime(r.timestamp))}</div>
        ${(r.match_reasons || []).length ? `<div class="reasons">${escapeHtml(r.match_reasons.join(" · "))}</div>` : ""}</span>
        <span class="score">${(Number(r.score) || 0).toFixed(2)}</span>
      </div>`).join("");
    body.querySelectorAll("[data-i]").forEach((el) => el.addEventListener("click", async () => {
      const r = results[Number(el.dataset.i)];
      if (r.cluster && r.cluster !== state.cluster) await openCity(r.cluster);
      openTrack(r.track_id, r);
    }));
  } catch (err) {
    body.innerHTML = `<div class="empty">Search failed: ${escapeHtml(err.message)}</div>`;
  }
}

/* ------------------------------------------------------------------ anomaly radar */

function anomalyRow(a) {
  return `<div class="anomaly ${a.kind === "spike" ? "spike" : "drop"}">
    <div class="rule-top"><span class="z">${a.z > 0 ? "+" : ""}${Number(a.z).toFixed(1)}σ</span>
    <span class="grow">${escapeHtml(a.camera_name || a.camera_id)}</span>
    <button class="btn btn-small" type="button" data-anom-cam="${escapeHtml(a.camera_id)}">Open</button></div>
    <div class="row-sub">${escapeHtml(a.message || a.kind)}</div></div>`;
}

async function openRadar() {
  state.radarOn = true;
  const body = showRight("radar", { title: "What's unusual right now", sub: "live baseline z-scores" });
  syncViewButtons();
  try {
    const data = await api.anomalies(state.cluster || "all");
    state.anomalies = state.cluster ? data : state.anomalies;
    if (!data.enabled) {
      body.innerHTML = `<div class="empty"><b>Radar is idle.</b> It only compares live detections against each camera's rolling baseline, and the live overlay is off. Nothing is inferred from archive replay, so there is nothing to flag.</div>`;
      return;
    }
    $("right-sub").textContent = `${data.samples ?? 0} samples · |z| ≥ ${data.z_threshold} · window ${data.window}`;
    body.innerHTML = (data.anomalies || []).length
      ? data.anomalies.map(anomalyRow).join("")
      : `<div class="empty">Nothing unusual. Every live camera is within its normal range${data.samples < data.min_samples ? ` (baselines still warming up: ${data.samples}/${data.min_samples} samples)` : ""}.</div>`;
    body.querySelectorAll("[data-anom-cam]").forEach((b) => b.addEventListener("click", async () => {
      const cam = b.dataset.anomCam;
      if (!state.cameraById.has(cam)) {
        const c = state.clusters.find((x) => x.id === data.anomalies.find((a) => a.camera_id === cam)?.cluster);
        if (c) await openCity(c.id);
      }
      openCamera(cam);
    }));
  } catch (err) {
    body.innerHTML = `<div class="empty">Radar unavailable: ${escapeHtml(err.message)}</div>`;
  }
}

function toggleRadar() {
  if (state.rightView === "radar") {
    state.radarOn = false;
    goBack();
  } else {
    openRadar();
  }
}

/* ------------------------------------------------------------------ alerts / tripwires drawer */

function applyAlerts(payload, fresh = []) {
  // Snapshots can land while an optimistic delete is in flight; keep the row
  // hidden until the server confirms it.
  const rules = withoutPending(payload?.rules || [], state.pendingDeletes);
  state.alerts = payload ? { ...payload, rules } : payload;
  state.tripwireCount = rules.filter((r) => r.enabled).length;
  updateStatusPill();
  for (const e of fresh) toast(`Tripwire · ${e.message}`, 4500, true);
  if (!$("rules-drawer").classList.contains("is-hidden")) renderDrawer();
}

async function refreshAlerts() {
  try { applyAlerts(await api.alerts()); } catch (err) { /* offline */ }
}

function ruleSignature(rules) {
  return (rules || []).map((r) => [
    r.id, r.enabled ? 1 : 0, r.name, r.type, r.class_name, r.camera_id, r.threshold, r.query,
  ].join("~")).join("|");
}

function renderDrawer() {
  const rules = state.alerts?.rules || [];
  const events = state.alerts?.events || [];
  $("rules-sub").textContent = `${rules.filter((r) => r.enabled).length} on`;
  const list = $("rules-list");
  // The alert socket pushes every 2 s. Rebuild the rows only when the rules
  // actually changed, so Test/Delete stay clickable, while an optimistic
  // delete still repaints immediately.
  const sig = ruleSignature(rules);
  if (sig !== drawerRuleSig) {
    drawerRuleSig = sig;
    list.innerHTML = ruleRows(rules);
    bindRuleRows(list);
  }
  $("alert-events").innerHTML = events.length
    ? events.slice(0, 30).map((e) => `<div class="event">${escapeHtml(e.message)}<div class="meta">${escapeHtml(e.rule_name)} · ${escapeHtml(fmtTime(e.timestamp))}${e.test ? " · test" : ""}</div></div>`).join("")
    : `<div class="empty">No alerts yet. When a tripwire fires, it shows up here.</div>`;
}

function openDrawer() {
  const d = $("rules-drawer");
  if (!d.classList.contains("is-hidden")) return closeDrawer();
  const slot = $("rule-form-slot");
  slot.innerHTML = ruleFormHtml(state.cameraId);
  bindRuleForm(slot);
  d.classList.remove("is-hidden");
  renderDrawer();
  refreshAlerts();
  syncViewButtons();
}
function closeDrawer() {
  $("rules-drawer").classList.add("is-hidden");
  syncViewButtons();
}

/* ------------------------------------------------------------------ BYO RTSP
 * Cameras are registered through the CLI or /api/byo by agents; the web UI has
 * no add-camera control. Existing BYO entries still render as pending markers.
 */

async function refreshByo() {
  try {
    state.byo = (await api.byo()).cameras || [];
    radar.setByo(state.byo);
  } catch (err) { /* noop */ }
}

/* ------------------------------------------------------------------ navigation */

function goBack() {
  if (document.body.classList.contains("feed-expanded")) return setExpanded(false);
  if (!$("rules-drawer").classList.contains("is-hidden")) return closeDrawer();
  if (state.rightView === "radar") state.radarOn = false;
  if (state.level === 4 && state.cameraId && state.cameraById.has(state.cameraId)) return openCamera(state.cameraId);
  if (state.level >= 3 || state.rightView) {
    radar.highlightSearch([]);
    return state.cluster ? backToCity() : (hideRight(), setLevel(1));
  }
  if (state.level === 2) return openWorld();
}

/* ------------------------------------------------------------------ command search */

function toggleOffline() {
  state.showOffline = !state.showOffline;
  $("btn-offline")?.setAttribute("aria-pressed", String(state.showOffline));
  paintMap();
  toast(state.showOffline ? "Offline cameras shown" : "Offline cameras hidden");
}

function paletteMatches(query) {
  const q = query.trim().toLowerCase();
  const items = [];
  const cities = state.clusters
    .filter((c) => !q || `${c.city || ""} ${c.name || ""} ${c.id}`.toLowerCase().includes(q))
    .slice(0, q ? 6 : 8);
  for (const c of cities) {
    items.push({
      kind: "city",
      label: clusterLabel(c),
      sub: `${c.camera_count ?? 0} cameras`,
      run: () => openCity(c.id),
    });
  }
  if (state.cluster) {
    const cams = state.cameras
      .filter((c) => !q || `${c.name} ${c.id}`.toLowerCase().includes(q))
      .slice(0, q ? 8 : 5);
    for (const c of cams) {
      items.push({
        kind: "camera",
        id: c.id,
        label: c.name,
        sub: [c.status_label || c.id, c.has_coordinates === false ? "no coordinates · search only" : ""]
          .filter(Boolean).join(" · "),
        run: () => openCamera(c.id),
      });
    }
  }
  return items.slice(0, 14);
}

function renderPalette() {
  const el = $("palette");
  const input = $("search-input");
  if (!state.palette.open) {
    el.classList.add("is-hidden");
    input.setAttribute("aria-expanded", "false");
    return;
  }
  el.classList.remove("is-hidden");
  input.setAttribute("aria-expanded", "true");
  const items = state.palette.items;
  if (!items.length) {
    el.innerHTML = `<div class="palette-empty">No matches. Press ↵ to search the street.</div>`;
    return;
  }
  state.palette.active = Math.max(0, Math.min(state.palette.active, items.length - 1));
  el.innerHTML = items.map((it, i) => `<button type="button" role="option" class="palette-item ${i === state.palette.active ? "is-active" : ""}" data-i="${i}" aria-selected="${i === state.palette.active}">
    <span class="palette-kind">${it.kind}</span>
    <span class="palette-label">${escapeHtml(it.label)}</span>
    <span class="palette-sub">${escapeHtml(it.sub || "")}</span>
    ${it.hint ? `<kbd>${it.hint}</kbd>` : ""}
  </button>`).join("") + `<div class="palette-foot">↑↓ move · ↵ open · Esc close · ⌘K focus</div>`;
  el.querySelectorAll("[data-i]").forEach((b) => b.addEventListener("mousedown", (e) => {
    e.preventDefault();
    runPaletteItem(items[Number(b.dataset.i)]);
  }));
}

let paletteToken = 0;

function openPalette(query) {
  const token = ++paletteToken;
  state.palette.open = true;
  state.palette.active = 0;
  state.palette.items = paletteMatches(query || "");
  renderPalette();
  const q = (query || "").trim();
  if (q.length < 2) return;
  // Cameras from every city: the palette's local list only knows the open
  // city, so one lightweight server query widens it without loading 19k rows.
  api.camerasSearch(q, 8).then((data) => {
    if (token !== paletteToken || !state.palette.open) return;
    const base = state.palette.items.filter((it) => it.kind !== "action");
    const seen = new Set(base.filter((it) => it.kind === "camera").map((it) => it.id));
    const extras = (data.cameras || [])
      .filter((c) => !seen.has(c.id))
      .map((c) => ({
        kind: "camera",
        id: c.id,
        label: c.name,
        sub: [
          c.city || c.cluster,
          c.status_label || c.id,
          c.has_coordinates === false ? "no coordinates" : "",
        ].filter(Boolean).join(" · "),
        run: async () => {
          if (c.cluster && c.cluster !== state.cluster) await openCity(c.cluster);
          openCamera(c.id);
        },
      }));
    state.palette.items = [...base, ...extras].slice(0, 14);
    renderPalette();
  }).catch(() => { /* offline: keep local matches */ });
}

function closePalette() {
  paletteToken++;
  state.palette.open = false;
  renderPalette();
}

function runPaletteItem(item) {
  if (!item) return;
  closePalette();
  $("search-input").value = "";
  $("search-input").blur();
  item.run();
}

function bind() {
  $("right-back").addEventListener("click", goBack);
  $("search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    closePalette();
    runSearch($("search-input").value);
  });

  const input = $("search-input");
  input.addEventListener("focus", () => openPalette(input.value));
  input.addEventListener("input", () => openPalette(input.value));
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!state.palette.open || !state.palette.items.length) return;
      e.preventDefault();
      const n = state.palette.items.length;
      state.palette.active = (state.palette.active + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
      renderPalette();
    } else if (e.key === "Enter" && state.palette.open && state.palette.items.length) {
      e.preventDefault();
      runPaletteItem(state.palette.items[state.palette.active]);
    } else if (e.key === "Escape" && state.palette.open) {
      e.stopPropagation();
      closePalette();
      input.blur();
    }
  });
  document.addEventListener("click", (e) => {
    if (state.palette.open && !$("search-form").contains(e.target)) closePalette();
  });

  $("status-pill").addEventListener("click", openDrawer);
  $("rules-close").addEventListener("click", closeDrawer);
  $("btn-world").addEventListener("click", openWorld);
  $("btn-radar").addEventListener("click", toggleRadar);
  $("btn-tripwires").addEventListener("click", openDrawer);
  $("btn-offline").addEventListener("click", toggleOffline);

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      input.focus();
      input.select();
      openPalette(input.value);
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const tag = (e.target?.tagName || "").toLowerCase();
    const typing = tag === "input" || tag === "textarea" || tag === "select";
    if (e.key === "Escape") {
      if (state.palette.open) { closePalette(); return; }
      if (typing) { e.target.blur(); return; }
      goBack();
      return;
    }
    if (typing) return;
    const k = e.key.toLowerCase();
    if (e.key === "/") { e.preventDefault(); input.focus(); }
    else if (k === "a") toggleRadar();
    else if (k === "r") openDrawer();
    else if (k === "l") {
      state.searchMode = state.searchMode === "live" ? "all" : "live";
      paintMap();
      if (state.rightView === "search") runSearch(state.lastQuery);
      toast(state.searchMode === "live" ? "Live only" : "Live + archive");
    }
    else if (k === "o") { const box = $("feed-overlay"); if (box) { box.checked = !box.checked; viewer?.setOverlay(box.checked); } }
    else if (e.key === "0") openWorld();
    else if (/^[1-9]$/.test(e.key)) {
      const c = state.clusters[Number(e.key) - 1];
      if (c) openCity(c.id);
    }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) viewer?.refresh(); });
}

async function boot() {
  bind();
  initIndoor();
  setLevel(1);
  updateStatusPill();
  syncViewButtons();
  await loadOverview();
  refreshByo();
  refreshAlerts();
  alertFeed.connect();
  setConn("live");
  document.body.dataset.ready = "1";

  setInterval(() => { if (state.level === 1) loadOverview(); }, 15000);
  setInterval(async () => {
    if (!state.cluster) return;
    try {
      const crowd = await api.crowd(state.cluster);
      state.crowdByCam = new Map((crowd.cameras || []).map((r) => [r.camera_id, r]));
      paintMap();
      if ($("cam-details")?.open) renderPulsePane();
    } catch (err) { /* noop */ }
  }, 8000);
  // Safety net when the socket is quiet.
  setInterval(async () => {
    if (!state.cluster || Date.now() - state.lastMessageAt < 6000) return;
    try { applySnapshot(await api.tracks(state.cluster)); } catch (err) { setConn("degraded"); }
  }, 4000);
}

boot();
