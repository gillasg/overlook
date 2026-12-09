// Overlook UI controller: four zoom levels with progressive disclosure.
//   1 World   — globe, city beacons with honest status counts
//   2 City    — camera status dots, FOV cones, search + filters
//   3 Camera  — lock-on panel: live feed & detections, plus history & rules
//   4 Target  — cross-camera trail on the map + handoff timeline
import { api } from "./api.js";
import { AlertFeed } from "./alerts.js";
import { RadarMap } from "./map.js";
import { CameraViewer, shortTrackId } from "./viewer.js";
import { TrackSocket } from "./ws.js";
import {
  $, classGroup, cropUrl, escapeHtml, fmtTime, relativeAge, setSeg, sourcePill, sparkline,
  statusPill, toast,
} from "./ui.js";

const STATUS_ORDER = { live: 0, degraded: 1, archive: 2, offline: 3 };

const state = {
  level: 1,
  overview: null,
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
  showOffline: false,
  showAllCams: false,
  lastMessageAt: 0,
  loadToken: 0,
  mapReady: false,
};
window.__overlookState = state;

let viewer = null;
let timelineCache = null;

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
  renderCrumbs();
}

function clusterLabel(c) {
  const name = String(c.name || c.id).split(" / ")[0];
  return c.city && !name.startsWith(c.city) ? `${c.city} — ${name}` : name;
}

function crumbSelect({ ariaLabel, value, options, isCurrent = false, onChange }) {
  const sel = document.createElement("select");
  sel.className = `crumb-select${isCurrent ? " is-current" : ""}`;
  sel.setAttribute("aria-label", ariaLabel);
  for (const o of options) {
    const opt = document.createElement("option");
    opt.value = o.value;
    opt.textContent = o.label;
    if (o.value === value) opt.selected = true;
    sel.appendChild(opt);
  }
  sel.addEventListener("change", () => onChange(sel.value));
  return sel;
}

function renderCrumbs() {
  const el = $("crumbs");
  el.innerHTML = "";
  const sep = () => el.insertAdjacentHTML("beforeend", `<span class="sep">/</span>`);
  const clusterOptions = state.clusters.map((c) => ({ value: c.id, label: clusterLabel(c) }));
  // World dropdown: pick World, or jump straight to any city.
  el.appendChild(crumbSelect({
    ariaLabel: "World or jump to a city",
    value: state.level >= 2 && state.cluster ? state.cluster : "",
    options: [{ value: "", label: "World" }, ...clusterOptions],
    isCurrent: state.level === 1,
    onChange: (v) => (v ? openCity(v) : openWorld()),
  }));
  if (state.clusterMeta && state.level >= 2) {
    sep();
    el.appendChild(crumbSelect({
      ariaLabel: "City",
      value: state.cluster,
      options: clusterOptions,
      isCurrent: state.level === 2,
      onChange: (v) => { if (v && v !== state.cluster) openCity(v); else backToCity(); },
    }));
  }
  const cam = state.cameraById.get(state.cameraId);
  if (cam && state.level >= 3) {
    sep();
    const camOptions = [...state.cameras]
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((c) => ({ value: c.id, label: c.name }));
    el.appendChild(crumbSelect({
      ariaLabel: "Camera in this city",
      value: state.cameraId,
      options: camOptions,
      isCurrent: state.level === 3,
      onChange: (v) => { if (v && v !== state.cameraId) openCamera(v); },
    }));
  }
  if (state.target && state.level >= 4) {
    sep();
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = state.target.label;
    b.className = "is-current";
    el.appendChild(b);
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
  return $("right-body");
}

function hideRight() {
  state.rightView = null;
  radar.rightPanel = false;
  document.body.classList.remove("feed-expanded");
  $("right-card").classList.add("is-hidden");
  viewer?.stop();
}

/* ------------------------------------------------------------------ level 1: world */

async function loadOverview() {
  try {
    const data = await api.overview();
    state.overview = data;
    state.clusters = data.clusters || [];
    radar.setClusters(state.clusters);
    if (state.level === 1) renderCityList();
    const n = state.clusters.reduce((a, c) => a + (c.anomalies || 0), 0);
    paintCount("anomaly-count", n);
  } catch (err) {
    toast(`overview failed: ${err.message}`);
  }
}

function countsHtml(counts = {}) {
  return `<span class="counts">${["live", "degraded", "archive"]
    .filter((k) => counts[k])
    .map((k) => `<span><i class="dot s-${k}"></i>${counts[k]}</span>`)
    .join("") || `<span><i class="dot s-offline"></i>0</span>`}</span>`;
}

function renderCityList() {
  const o = state.overview;
  $("left-title").textContent = "Cities";
  const t = o?.status_counts || {};
  $("left-sub").textContent = o ? `${t.live || 0} live · ${(t.degraded || 0)} degraded · ${t.archive || 0} archive` : "--";
  const body = $("left-body");
  if (!state.clusters.length) {
    body.innerHTML = `<div class="empty">No camera clusters are configured.</div>`;
    return;
  }
  const byCity = new Map();
  for (const c of state.clusters) {
    const k = c.city || "Other";
    if (!byCity.has(k)) byCity.set(k, []);
    byCity.get(k).push(c);
  }
  let html = o && !o.live_overlay
    ? `<div class="banner is-info">Live overlay is off. Cameras show their last verified archive sample; nothing on screen is presented as live.</div>`
    : "";
  let index = 0;
  for (const [city, items] of byCity) {
    html += `<div class="city-group">${escapeHtml(city)}</div>`;
    for (const c of items) {
      index += 1;
      const live = c.live_detections ? `${c.live_detections} live det.` : "";
      html += `<button class="row" type="button" data-cluster="${escapeHtml(c.id)}">
        <i class="dot s-${c.status_counts?.live ? "live" : c.status_counts?.degraded ? "degraded" : c.status_counts?.archive ? "archive" : "offline"}"></i>
        <span style="min-width:0"><div class="row-title">${escapeHtml(String(c.name).split(" / ")[0])}</div>
        <div class="row-sub">${c.camera_count} cameras${live ? ` · ${live}` : ""}${c.anomalies ? ` · ${c.anomalies} anomalies` : ""}</div></span>
        <span class="row-side">${countsHtml(c.status_counts)} <kbd>${index}</kbd></span>
      </button>`;
    }
  }
  body.innerHTML = html;
  body.querySelectorAll("[data-cluster]").forEach((b) => b.addEventListener("click", () => openCity(b.dataset.cluster)));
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
  renderCityList();
  loadOverview();
}

/* ------------------------------------------------------------------ level 2: city */

async function openCity(id) {
  const token = ++state.loadToken;
  state.showAllCams = false;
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
  $("left-title").textContent = meta ? String(meta.name).split(" / ")[0] : id;
  // Determinate loading cue (known catalogue size) + skeleton rows, so a
  // 1,000-camera city never looks frozen while its payloads are in flight.
  $("left-sub").textContent = meta?.camera_count ? `${meta.camera_count} cameras · loading…` : "loading…";
  $("left-body").innerHTML = `<div class="skel-row"></div>`.repeat(6);
  try {
    const [cluster, snap] = await Promise.all([api.cluster(id), api.tracks(id)]);
    if (token !== state.loadToken) return;
    state.clusterMeta = { ...meta, ...cluster };
    state.cameras = cluster.cameras || [];
    state.cameraById = new Map(state.cameras.map((c) => [c.id, c]));
    state.crowdByCam = new Map();
    state.trajectories = snap.trajectories || [];
    if (!meta) radar.flyCluster(state.clusterMeta);
    applySnapshot(snap);
    renderCameraList();
    renderCrumbs();
    socket.connect(id);
    document.body.dataset.clusterReady = id;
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
      renderCameraList();
      if (state.radarOn) openRadar();
      else if (state.lastQuery && state.scope === "city") runSearch(state.lastQuery);
    });
  } catch (err) {
    $("left-sub").textContent = "failed to load";
    $("left-body").innerHTML = `<div class="empty">Could not load this city: ${escapeHtml(err.message)}</div>`;
  }
}

function backToCity() {
  state.cameraId = null;
  state.target = null;
  hideRight();
  radar.clearTrace();
  radar.setCameras(state.cameras, null);
  setLevel(2);
  renderCameraList();
  if (state.clusterMeta) radar.flyCluster(state.clusterMeta);
}

function liveCountByCamera() {
  const m = new Map();
  for (const t of state.tracks) if (t.source === "live" && t.active) m.set(t.camera_id, (m.get(t.camera_id) || 0) + 1);
  return m;
}

function renderCameraList() {
  if (state.level < 2 || !state.cluster) return;
  const cams = [...state.cameras]
    .filter((c) => state.showOffline || c.status !== "offline")
    .sort((a, b) => (STATUS_ORDER[a.status] ?? 9) - (STATUS_ORDER[b.status] ?? 9) || a.name.localeCompare(b.name));
  const counts = { live: 0, degraded: 0, archive: 0, offline: 0 };
  for (const c of state.cameras) counts[c.status] = (counts[c.status] || 0) + 1;
  $("left-title").textContent = String(state.clusterMeta?.name || state.cluster).split(" / ")[0];
  $("left-sub").textContent = `${state.cameras.length} cameras · ${counts.live} live`;
  const live = liveCountByCamera();
  const body = $("left-body");
  const scroll = body.scrollTop;
  let html = "";
  if (!counts.live) {
    html += `<div class="banner">No camera in this city has a fresh live frame right now. Dots show the honest state of each feed.</div>`;
  }
  const LIMIT = state.showAllCams ? cams.length : 150;
  const shown = cams.slice(0, LIMIT);
  html += shown.map((c) => {
    const crowd = state.crowdByCam.get(c.id);
    const det = live.get(c.id);
    const frameSub = c.last_frame_age_s != null && c.last_frame_age_s !== ""
      ? `frame ${relativeAge(c.last_frame_age_s)}`
      : (c.snapshot_only ? "live snapshot feed" : "live");
    const sub = [
      c.status === "live" ? frameSub : c.status_label,
      det ? `${det} live det.` : "",
    ].filter(Boolean).join(" · ");
    return `<button class="row ${c.id === state.cameraId ? "is-on" : ""}" type="button" data-cam="${escapeHtml(c.id)}">
      <i class="dot s-${c.status}"></i>
      <span style="min-width:0"><div class="row-title">${escapeHtml(c.name)}</div><div class="row-sub">${escapeHtml(sub)}</div></span>
      <span class="row-side">${crowd?.trend?.length ? sparkline(crowd.trend) : escapeHtml(c.resolution || "")}</span>
    </button>`;
  }).join("") || `<div class="empty">All cameras here are offline. Tick “Offline” below to show them.</div>`;
  if (cams.length > LIMIT) {
    html += `<div class="show-all-row"><button class="btn btn-small" type="button" id="show-all-cams">Show all ${cams.length} cameras</button></div>`;
  }
  body.innerHTML = html;
  body.scrollTop = scroll;
  body.querySelectorAll("[data-cam]").forEach((b) => b.addEventListener("click", () => openCamera(b.dataset.cam)));
  $("show-all-cams")?.addEventListener("click", () => { state.showAllCams = true; renderCameraList(); });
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
  radar.setClusters(state.clusters);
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
  timelineCache = null;
  radar.clearTrace();
  setLevel(3);
  radar.setCameras(state.cameras, id);
  renderCameraList();
  const body = showRight("camera", { title: cam.name, sub: `${cam.operator || "public feed"} · ${cam.resolution || ""}`, pill: statusPill(cam.status) });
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
  body.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
  paintFeedSource(false, cam.last_available_at);
  setTab("info");
  radar.flyTo(cam.lat, cam.lon, 17.3);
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

function setTab(tab) {
  const body = $("right-body");
  body.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("is-on", b.dataset.tab === tab));
  body.querySelectorAll(".tab").forEach((p) => p.classList.toggle("is-hidden", p.dataset.pane !== tab));
  if (tab === "info") renderInfoPane();
  if (tab === "history") renderHistoryPane();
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
  const active = $("right-body").querySelector(".tabs .is-on")?.dataset.tab;
  if (active === "info") renderInfoPane();
}

function renderInfoPane() {
  const pane = $("pane-info");
  const cam = state.cameraById.get(state.cameraId);
  if (!pane || !cam) return;
  const tracks = cameraTracks(cam.id);
  const live = tracks.filter((t) => t.source === "live");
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
      <div><label>Live detections now</label><span>${crowd?.live?.total ?? live.length}</span></div>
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

function ruleRows(rules) {
  if (!rules.length) return `<div class="empty">No tripwires yet.</div>`;
  return rules.map((r) => `
    <div class="rule" data-rule="${escapeHtml(r.id)}">
      <div class="rule-top">
        <input type="checkbox" data-act="toggle" ${r.enabled ? "checked" : ""} aria-label="Enable" />
        <span class="grow">${escapeHtml(r.name)}</span>
        <span class="pill">${escapeHtml(r.type.replace("_", " "))}</span>
      </div>
      <div class="rule-sub">${escapeHtml(r.class_name || "any")} · ${escapeHtml(state.cameraById.get(r.camera_id)?.name || r.camera_id || "all")} · ${r.type === "query_match" ? `“${escapeHtml(r.query || "")}”` : `threshold ${r.threshold}`}</div>
      <div class="rule-actions">
        <button class="btn btn-small" type="button" data-act="test">Test</button>
        <button class="btn btn-small btn-danger" type="button" data-act="delete">Delete</button>
      </div>
    </div>`).join("");
}

function bindRuleRows(root) {
  root.querySelectorAll("[data-rule]").forEach((row) => {
    const id = row.dataset.rule;
    row.querySelector('[data-act="toggle"]').addEventListener("change", async (e) => {
      try { await api.alertUpdate(id, { enabled: e.target.checked }); await refreshAlerts(); } catch (err) { toast(err.message); }
    });
    row.querySelector('[data-act="test"]').addEventListener("click", async () => {
      try { await api.alertTest(id); await refreshAlerts(); toast("test event logged (marked as test)"); } catch (err) { toast(err.message); }
    });
    row.querySelector('[data-act="delete"]').addEventListener("click", async () => {
      try { await api.alertDelete(id); await refreshAlerts(); if (state.rightView === "camera") renderRulesPane(); } catch (err) { toast(err.message); }
    });
  });
}

function renderRulesPane() {
  const pane = $("history-rules");
  if (!pane) return;
  const id = state.cameraId;
  const rules = (state.alerts?.rules || []).filter((r) => r.camera_id === id || r.camera_id === "all");
  pane.innerHTML = `<h3>Rules for this camera</h3><p class="note">Standing rules run on live detections only. Nothing fires from past recordings.</p>
    ${ruleFormHtml(id)}<h3>Rules covering this camera</h3><div id="pane-rule-list">${ruleRows(rules)}</div>`;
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
  $("btn-anomaly").setAttribute("aria-pressed", "true");
  const body = showRight("radar", { title: "What's unusual right now", sub: "live baseline z-scores" });
  try {
    const data = await api.anomalies(state.cluster || "all");
    state.anomalies = state.cluster ? data : state.anomalies;
    paintCount("anomaly-count", (data.anomalies || []).length);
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
    $("btn-anomaly").setAttribute("aria-pressed", "false");
    goBack();
  } else {
    openRadar();
  }
}

/* ------------------------------------------------------------------ alerts / tripwires drawer */

function paintCount(id, n, hot = false) {
  const el = $(id);
  if (!el) return;
  el.textContent = String(Math.min(99, n));
  el.classList.toggle("is-hot", hot || false);
}

function applyAlerts(payload, fresh = []) {
  state.alerts = payload;
  const rules = payload?.rules || [];
  paintCount("rule-count", rules.filter((r) => r.enabled).length, fresh.length > 0);
  for (const e of fresh) toast(`Tripwire · ${e.message}`, 4500, true);
  if (!$("rules-drawer").classList.contains("is-hidden")) renderDrawer();
}

async function refreshAlerts() {
  try { applyAlerts(await api.alerts()); } catch (err) { /* offline */ }
}

function renderDrawer() {
  const rules = state.alerts?.rules || [];
  const events = state.alerts?.events || [];
  $("rules-sub").textContent = `${rules.filter((r) => r.enabled).length} armed`;
  const list = $("rules-list");
  if (!list.contains(document.activeElement)) {
    list.innerHTML = ruleRows(rules);
    bindRuleRows(list);
  }
  $("alert-events").innerHTML = events.length
    ? events.slice(0, 40).map((e) => `<div class="event">${escapeHtml(e.message)}<div class="meta">${escapeHtml(e.rule_name)} · ${escapeHtml(fmtTime(e.timestamp))}${e.test ? " · test" : ""}</div></div>`).join("")
    : `<div class="empty">No events yet.</div>`;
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
}
function closeDrawer() { $("rules-drawer").classList.add("is-hidden"); }

/* ------------------------------------------------------------------ BYO RTSP */

async function refreshByo() {
  try {
    state.byo = (await api.byo()).cameras || [];
    radar.setByo(state.byo);
  } catch (err) { /* noop */ }
}

function renderByoList() {
  const el = $("byo-list");
  el.innerHTML = state.byo.length
    ? `<h3>Your cameras</h3>${state.byo.map((c) => `<div class="det"><i class="dot s-pending"></i><span class="grow">${escapeHtml(c.name)} <span class="muted mono">${escapeHtml(c.url)}</span></span><button class="btn btn-small btn-danger" type="button" data-byo="${escapeHtml(c.id)}">Remove</button></div>`).join("")}`
    : "";
  el.querySelectorAll("[data-byo]").forEach((b) => b.addEventListener("click", async () => {
    await api.byoDelete(b.dataset.byo).catch(() => null);
    await refreshByo();
    renderByoList();
  }));
}

function openByo() {
  const c = state.mapReady ? radar.map.getCenter() : null;
  if (c) {
    $("byo-lat").value = c.lat.toFixed(6);
    $("byo-lon").value = c.lng.toFixed(6);
  }
  $("byo-error").textContent = "";
  renderByoList();
  $("byo-modal").classList.remove("is-hidden");
  $("byo-name").focus();
}
function closeByo() { $("byo-modal").classList.add("is-hidden"); }

/* ------------------------------------------------------------------ navigation */

function goBack() {
  if (document.body.classList.contains("feed-expanded")) return setExpanded(false);
  if (!$("byo-modal").classList.contains("is-hidden")) return closeByo();
  if (!$("rules-drawer").classList.contains("is-hidden")) return closeDrawer();
  if (state.rightView === "radar") {
    state.radarOn = false;
    $("btn-anomaly").setAttribute("aria-pressed", "false");
  }
  if (state.level === 4 && state.cameraId && state.cameraById.has(state.cameraId)) return openCamera(state.cameraId);
  if (state.level >= 3 || state.rightView) {
    radar.highlightSearch([]);
    return state.cluster ? backToCity() : (hideRight(), setLevel(1));
  }
  if (state.level === 2) return openWorld();
}

function bind() {
  $("right-back").addEventListener("click", goBack);
  $("search-form").addEventListener("submit", (e) => { e.preventDefault(); runSearch($("search-input").value); });
  const seg = (id, attr, fn) => $(id).querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    setSeg($(id), attr, b.dataset[attr]);
    fn(b.dataset[attr]);
  }));
  seg("scope-seg", "scope", (v) => { state.scope = v; if (state.lastQuery) runSearch(state.lastQuery); });
  seg("class-seg", "class", (v) => {
    state.classFilter = v;
    paintMap();
    if (state.rightView === "search") runSearch(state.lastQuery);
    if (state.rightView === "camera" && $("right-body").querySelector('.tabs .is-on')?.dataset.tab === "history") renderHistoryPane();
  });
  seg("window-seg", "window", (v) => { state.searchWindow = v; if (state.rightView === "search") runSearch(state.lastQuery); });
  seg("mode-seg", "mode", (v) => { state.searchMode = v; paintMap(); if (state.rightView === "search") runSearch(state.lastQuery); });
  $("show-offline").addEventListener("change", (e) => { state.showOffline = e.target.checked; paintMap(); renderCameraList(); });
  $("btn-anomaly").addEventListener("click", toggleRadar);
  $("btn-rules").addEventListener("click", openDrawer);
  $("rules-close").addEventListener("click", closeDrawer);
  $("btn-add-cam").addEventListener("click", openByo);
  $("byo-cancel").addEventListener("click", closeByo);
  $("byo-modal").addEventListener("click", (e) => { if (e.target.id === "byo-modal") closeByo(); });
  $("byo-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api.byoAdd({
        name: $("byo-name").value.trim() || "My camera",
        url: $("byo-url").value.trim(),
        lat: Number($("byo-lat").value),
        lon: Number($("byo-lon").value),
        heading_deg: Number($("byo-heading").value || 0),
      });
      $("byo-url").value = "";
      await refreshByo();
      renderByoList();
      toast("camera added · pending local ingest");
    } catch (err) {
      $("byo-error").textContent = /url must be/.test(err.message) ? "Enter an rtsp:// or rtsps:// URL." : err.message.slice(0, 160);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const tag = (e.target?.tagName || "").toLowerCase();
    const typing = tag === "input" || tag === "textarea" || tag === "select";
    if (e.key === "Escape") {
      if (typing) { e.target.blur(); return; }
      goBack();
      return;
    }
    if (typing) return;
    const k = e.key.toLowerCase();
    if (e.key === "/") { e.preventDefault(); $("search-input").focus(); }
    else if (k === "a") toggleRadar();
    else if (k === "r") openDrawer();
    else if (k === "n") { e.preventDefault(); openByo(); }
    else if (k === "l") $("mode-seg").querySelector(`[data-mode="${state.searchMode === "live" ? "all" : "live"}"]`).click();
    else if (k === "o") { const box = $("feed-overlay"); if (box) { box.checked = !box.checked; viewer?.setOverlay(box.checked); } }
    else if (e.key === "0") openWorld();
    else if (/^[1-9]$/.test(e.key)) {
      const c = state.clusters[Number(e.key) - 1];
      if (c) openCity(c.id);
    }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) viewer?.refresh(); });
}

function tick() {
  $("clock").textContent = new Date().toLocaleTimeString([], { hour12: false });
}

async function boot() {
  bind();
  setLevel(1);
  setInterval(tick, 1000);
  tick();
  await loadOverview();
  renderCityList();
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
      renderCameraList();
    } catch (err) { /* noop */ }
  }, 8000);
  // Safety net when the socket is quiet.
  setInterval(async () => {
    if (!state.cluster || Date.now() - state.lastMessageAt < 6000) return;
    try { applySnapshot(await api.tracks(state.cluster)); } catch (err) { setConn("degraded"); }
  }, 4000);
}

boot();
