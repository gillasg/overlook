import { api } from "./api.js";
import { AlertFeed } from "./alerts.js";
import { RadarMap } from "./map.js";
import { CameraViewer, paintBadge } from "./viewer.js";
import { TrackSocket } from "./ws.js";
import {
  clock, escapeHtml, hideDetail, hideResults, markActiveCamera, renderAlerts,
  renderAnomalies, renderCameraList, renderClusterMeta, renderClusterSwitcher,
  renderInspectorLinks, renderSearchResults, renderTrackDetail, renderTrajectories,
  renderTrajectoryDetail, setMode, setStats, toast,
} from "./ui.js";

const state = {
  cluster: "shinjuku",
  clusters: [],
  clusterMeta: null,
  cameras: [],
  cameraById: new Map(),
  tracks: [],
  trackById: new Map(),
  entities: [],
  trajectories: [],
  trajectorySelected: null,
  anomalies: null,
  trajVisible: true,
  mapReady: false,
  lastSnapshot: null,
  lastMessageAt: 0,
  loadToken: 0,
  searchMode: "all",
  searchWindow: "all",
  searchSort: "relevance",
  lastQuery: "",
  lastSearch: null,
  inspectorId: null,
  inspector: null,
  inspectorFeed: null,
  wallOpen: false,
  wallGrid: 2,
  wallViewers: [],
  crowd: null,
  crowdByCam: new Map(),
  buildings: true,
  heat: false,
  alerts: null,
};

const $ = (id) => document.getElementById(id);

// Exposed read-only for the headless smoke test and debugging.
window.__overlookState = state;

const radar = new RadarMap("map", {
  onReady: () => {
    state.mapReady = true;
    refreshMap();
  },
  onTrackClick: (id) => selectTrack(id),
  onCameraClick: (id) => openCamera(id),
  onCameraFeed: (id) => openCamera(id, { popup: false }),
  onTrajectoryClick: (id) => {
    const trajectory = (state.lastSnapshot?.trajectories || state.trajectories).find(
      (t) => t.entity_id === id || t.trajectory_id === id,
    );
    if (trajectory) openTrajectory(trajectory);
  },
});

const socket = new TrackSocket(
  (snap) => {
    state.lastMessageAt = Date.now();
    state.lastSnapshot = snap;
    applySnapshot(snap);
  },
  (status) => {
    if (status === "live") setMode("LIVE + REPLAY", "live");
    else if (status === "reconnecting") setMode("RECONNECTING", "degraded");
    else if (status === "connecting") setMode("CONNECTING", "degraded");
  },
);

const alertFeed = new AlertFeed({
  onSnapshot: (payload, fresh) => applyAlerts(payload, fresh),
  onStatus: (status) => {
    if (status === "reconnecting" || status === "degraded") {
      $("alert-badge")?.classList.add("is-hot");
    }
  },
});

function initInspector() {
  state.inspector = new CameraViewer({
    img: $("inspector-img"),
    canvas: $("inspector-canvas"),
    empty: $("inspector-empty"),
    badge: $("inspector-badge"),
    name: $("inspector-name"),
    meta: $("inspector-meta"),
    telemetry: $("inspector-telemetry"),
    detections: $("inspector-detections"),
  });
  $("inspector-close").addEventListener("click", closeInspector);
  $("inspector-map").addEventListener("click", () => {
    const cam = state.cameraById.get(state.inspectorId);
    if (cam) radar.flyTo(cam.lat, cam.lon, 17.4);
  });
  $("inspector-wall").addEventListener("click", openWall);
}

function cameraTracks(cameraId) {
  return state.tracks.filter(
    (t) => t.camera_id === cameraId && (t.is_live || t.source === "live" || t.active),
  );
}

function activityByCamera() {
  const counts = new Map();
  for (const track of state.tracks) {
    if (track.source !== "live" || !track.active) continue;
    counts.set(track.camera_id, (counts.get(track.camera_id) || 0) + 1);
  }
  return counts;
}

function refreshMap() {
  if (!state.mapReady) return;
  radar.updateCameras(state.cameras);
  radar.updateActivity(activityByCamera());
  if (state.clusterMeta) radar.setCluster(state.clusterMeta);
  const snap = state.lastSnapshot;
  if (snap) {
    radar.updateTracks(snap.tracks || []);
    radar.drawLinks(snap.links || []);
    radar.drawTrajectories(snap.trajectories || state.trajectories);
  }
}

function applySnapshot(snap) {
  state.lastSnapshot = snap;
  state.tracks = snap.tracks || [];
  state.trackById = new Map(state.tracks.map((t) => [t.id, t]));
  if (snap.cameras?.length) {
    state.cameras = snap.cameras;
    state.cameraById = new Map(state.cameras.map((c) => [c.id, c]));
  }
  setStats(snap);
  radar.updateTracks(state.tracks);
  radar.drawLinks(snap.links || []);
  if (snap.trajectories) {
    state.trajectories = snap.trajectories;
    radar.drawTrajectories(snap.trajectories);
  }
  radar.updateActivity(activityByCamera());
  updateOpenViewers();
}

function updateOpenViewers() {
  if (state.inspectorId && state.inspector) {
    const cam = state.cameraById.get(state.inspectorId);
    state.inspector.updateMeta(cam, state.crowdByCam.get(state.inspectorId));
    state.inspector.setTracks(cameraTracks(state.inspectorId));
    if (state.lastSnapshot) {
      renderInspectorLinks(
        (state.lastSnapshot.links || []).filter((link) => (link.cameras || []).includes(state.inspectorId)),
      );
    }
  }
  for (const entry of state.wallViewers) {
    const cam = state.cameraById.get(entry.cameraId);
    if (!cam) continue;
    entry.viewer.updateMeta(cam, state.crowdByCam.get(cam.id));
    entry.viewer.setTracks(cameraTracks(cam.id));
  }
}

async function loadCluster(id) {
  const token = ++state.loadToken;
  state.cluster = id;
  state.trajectorySelected = null;
  document.body.dataset.clusterReady = "";
  renderClusterSwitcher(state.clusters, id, loadCluster);
  closeInspector();
  closeWall();
  hideDetail();
  hideResults();
  radar.clearTrace();
  radar.highlightSearch([]);
  try {
    const [cluster, snap, entities, crowd, trajectories, anomalies] = await Promise.all([
      api.cluster(id),
      api.tracks(id),
      api.entities(id),
      api.crowd(id).catch(() => null),
      api.trajectories(id).catch(() => null),
      api.anomalies(id).catch(() => null),
    ]);
    if (token !== state.loadToken) return; // a newer cluster switch won
    state.clusterMeta = cluster;
    state.cameras = cluster.cameras || [];
    state.cameraById = new Map(state.cameras.map((c) => [c.id, c]));
    state.entities = entities.entities || [];
    state.crowd = crowd;
    state.crowdByCam = new Map((crowd?.cameras || []).map((row) => [row.camera_id, row]));
    state.trajectories = trajectories?.trajectories || snap.trajectories || [];
    state.anomalies = anomalies;
    renderCameraList(state.cameras, (cam) => openCamera(cam.id), state.crowdByCam);
    renderClusterMeta(cluster);
    renderTrajectories(trajectories || { trajectories: state.trajectories }, {
      onSelect: openTrajectory,
    });
    renderAnomalies(anomalies, { onTriage: triageAnomaly });
    $("wall-cluster").textContent = (cluster.name || id).toUpperCase();
    applySnapshot(snap);
    refreshMap();
    socket.connect(id);
    const meta = state.clusters.find((c) => c.id === id);
    if (meta) {
      toast(`${meta.name} · ${meta.camera_count} cameras · ${meta.track_count} tracks`);
    }
    if (state.lastQuery) runSearch(state.lastQuery);
    document.body.dataset.clusterReady = id;
  } catch (err) {
    console.error(err);
    document.body.dataset.clusterError = `${id}: ${err.message}`;
    toast(`cluster load failed: ${err.message}`);
  }
}

async function refreshCrowd() {
  if (!state.cluster) return;
  try {
    const crowd = await api.crowd(state.cluster);
    state.crowd = crowd;
    state.crowdByCam = new Map((crowd.cameras || []).map((row) => [row.camera_id, row]));
    const list = $("camera-list");
    const scroll = list.scrollTop;
    renderCameraList(state.cameras, (cam) => openCamera(cam.id), state.crowdByCam);
    list.scrollTop = scroll;
    markActiveCamera(state.inspectorId);
    updateOpenViewers();
  } catch (err) {
    console.warn("crowd refresh failed", err);
  }
}

async function openCamera(id, { popup = true } = {}) {
  const cam = state.cameraById.get(id);
  if (!cam) return;
  state.inspectorId = id;
  const panel = $("inspector");
  panel.classList.remove("is-hidden");
  $("inspector-empty").classList.add("is-hidden");
  paintBadge($("inspector-badge"), cam.feed_state === "LIVE" ? "live" : "archive", cam.last_frame_age_s);
  state.inspector.setCamera(cam, {
    tracks: cameraTracks(id),
    crowd: state.crowdByCam.get(id),
  });
  state.inspector.start(cam.feed_state === "LIVE" ? 1400 : 2000);
  markActiveCamera(id);
  radar.flyTo(cam.lat, cam.lon, 17.2);
  if (popup) radar.cameraPopup(state.cameraById, id);
  try {
    const telemetry = await api.cameraTelemetry(id);
    if (state.inspectorId !== id) return;
    state.inspectorFeed = telemetry.frame;
    state.inspector.setCamera(telemetry.camera, {
      tracks: cameraTracks(id),
      crowd: telemetry.crowd,
    });
    renderInspectorLinks(telemetry.links);
    state.inspector.start(telemetry.camera.feed_state === "LIVE" ? 1400 : 2000);
  } catch (err) {
    // A camera without a cached frame still opens with the archive placeholder.
    $("inspector-empty").classList.remove("is-hidden");
  }
  toast(`${cam.name} · ${cam.feed_state}`);
}

function openTrajectory(trajectory) {
  if (!trajectory) return;
  state.trajectorySelected = trajectory.entity_id;
  renderTrajectoryDetail(trajectory, { onOpenCamera: (id) => openCamera(id) });
  const nodes = trajectory.nodes || [];
  radar.drawTrace(
    nodes.map((n) => ({ lat: n.enter_lat ?? n.lat, lon: n.enter_lon ?? n.lon })),
    trajectory.entity_id,
  );
  if (nodes.length) {
    radar.flyTo(nodes[0].enter_lat ?? nodes[0].lat, nodes[0].enter_lon ?? nodes[0].lon, 15.4);
  }
  $("btn-trajectories").classList.add("is-on");
}

async function refreshTrajectories() {
  try {
    const data = await api.trajectories(state.cluster);
    state.trajectories = data.trajectories || [];
    radar.drawTrajectories(state.trajectories);
    if (!state.trajectorySelected) {
      renderTrajectories(data, { onSelect: openTrajectory });
    }
  } catch (err) {
    console.warn("trajectory refresh failed", err);
  }
}

function toggleTrajectories(force) {
  const panel = $("trajectory-panel");
  const hidden = panel.classList.contains("is-hidden");
  state.trajVisible = force == null ? hidden : !!force;
  $("btn-trajectories").classList.toggle("is-on", state.trajVisible);
  $("toggle-traj").checked = state.trajVisible;
  radar.toggleLayer("traj", state.trajVisible);
  panel.classList.toggle("is-hidden", !state.trajVisible);
  if (state.trajVisible) {
    state.trajectorySelected = null;
    refreshTrajectories();
  }
}

async function refreshAnomalies() {
  try {
    const data = await api.anomalies(state.cluster);
    state.anomalies = data;
    renderAnomalies(data, { onTriage: triageAnomaly });
    const badge = $("anomaly-badge");
    if (badge) badge.textContent = String((data.anomalies || []).length);
  } catch (err) {
    console.warn("anomaly refresh failed", err);
  }
}

function openAnomalies() {
  const panel = $("anomaly-panel");
  panel.classList.toggle("is-hidden");
  $("btn-anomalies").classList.toggle("is-on", !panel.classList.contains("is-hidden"));
  if (!panel.classList.contains("is-hidden")) refreshAnomalies();
}

async function triageAnomaly(cameraId, watchlist = "") {
  const anomaly = (state.anomalies?.anomalies || []).find((a) => a.camera_id === cameraId);
  try {
    const res = await api.triage({
      camera_id: cameraId,
      anomaly: anomaly || null,
      watchlist: watchlist || "fire truck, sudden crowd surge",
    });
    if (res.ok) {
      toast(`TRIAGE · ${res.verdict} · ${res.reason}`, 6000, true);
    } else if (res.skipped) {
      toast("triage disabled: set OVERLOOK_GEMINI_DECISION_ENABLED=1 + GEMINI_API_KEY");
    } else {
      toast(`triage failed: ${res.error || "unknown"}`, 5000);
    }
  } catch (err) {
    toast(`triage failed: ${err.message}`);
  }
}

function closeInspector() {
  const panel = $("inspector");
  if (panel) panel.classList.add("is-hidden");
  state.inspector?.stop();
  state.inspectorId = null;
  markActiveCamera(null);
}

async function selectTrack(id, fallback = null) {
  try {
    const detail = await api.track(id);
    state.trackById.set(id, { ...(state.trackById.get(id) || {}), ...detail });
    renderTrackDetail(detail, { onOpenCamera: openCamera });
    radar.drawTrace(detail.path || [], detail.entity_id);
    radar.flyTo(detail.lat, detail.lon, 17.4);
  } catch (err) {
    if (!fallback) {
      console.error(err);
      toast(`track lookup failed: ${err.message}`);
      return;
    }
    const detail = {
      id: fallback.track_id || id,
      class_name: fallback.class_name || "object",
      camera_id: fallback.camera_id,
      camera_name: fallback.camera_name || fallback.camera_id,
      cluster: fallback.cluster,
      confidence: fallback.score || 0,
      lat: fallback.lat,
      lon: fallback.lon,
      duration: fallback.duration || 0,
      entity_id: fallback.entity_id || fallback.track_id || id,
      source: fallback.source || "archive",
      timestamp: fallback.timestamp,
      age_s: fallback.age_s,
      crop: fallback.crop || "",
      entity: null,
      path: [],
    };
    renderTrackDetail(detail, { onOpenCamera: openCamera });
    radar.drawTrace([], detail.entity_id);
    radar.flyTo(detail.lat, detail.lon, 17.4);
    toast("archive match · no replay trace in this build");
  }
}

async function runSearch(q) {
  const query = (q || "").trim();
  if (query.length < 2) return;
  state.lastQuery = query;
  try {
    setMode("SEARCHING", "degraded");
    const data = await api.search(
      query,
      state.cluster,
      12,
      state.searchMode,
      state.searchWindow,
      state.searchSort,
    );
    state.lastSearch = data;
    renderSearchResults(data, {
      onSelect: (r) => {
        hideResults();
        selectTrack(r.track_id, r);
      },
      onOpenCamera: (cameraId) => openCamera(cameraId),
    });
    radar.highlightSearch(data.highlights || data.results || []);
    setMode("LIVE + REPLAY", "live");
  } catch (err) {
    console.error(err);
    toast(`search failed: ${err.message}`);
    setMode("LIVE + REPLAY", "degraded");
  }
}

function setSearchMode(mode) {
  state.searchMode = mode;
  document.querySelectorAll("#mode-tabs button").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.mode === mode);
    b.classList.toggle("is-archive-tab", mode === "historical" && b.dataset.mode === "historical");
  });
  if (state.lastQuery) runSearch(state.lastQuery);
}

function setSearchWindow(windowValue) {
  state.searchWindow = windowValue;
  document.querySelectorAll("#window-tabs button").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.window === windowValue);
  });
  if (state.lastQuery) runSearch(state.lastQuery);
}

function setSearchSort(sort) {
  state.searchSort = sort;
  if (state.lastQuery) runSearch(state.lastQuery);
}

function toggleLiveOnly() {
  setSearchMode(state.searchMode === "live" ? "all" : "live");
  toast(state.searchMode === "live" ? "search: LIVE ONLY" : "search: ALL");
}

function toggleHeat(force) {
  state.heat = force == null ? !state.heat : !!force;
  $("toggle-heat").checked = state.heat;
  $("btn-heat").classList.toggle("is-on", state.heat);
  radar.toggleLayer("heat", state.heat);
}

function toggleBuildings(force) {
  state.buildings = force == null ? !state.buildings : !!force;
  $("btn-buildings").classList.toggle("is-on", state.buildings);
  $("buildings-label").textContent = state.buildings ? "3D BUILDINGS ON" : "3D BUILDINGS OFF";
  radar.toggleBuildings(state.buildings);
}

function openWall() {
  if (state.wallOpen) {
    closeWall();
    return;
  }
  closeAlertsDrawer();
  state.wallOpen = true;
  $("wall-modal").classList.remove("is-hidden");
  buildWall();
}

function closeWall() {
  if (!state.wallOpen) return;
  state.wallOpen = false;
  for (const entry of state.wallViewers) entry.viewer.destroy();
  state.wallViewers = [];
  $("wall-grid").innerHTML = "";
  $("wall-modal").classList.add("is-hidden");
}

function buildWall() {
  for (const entry of state.wallViewers) entry.viewer.destroy();
  state.wallViewers = [];
  const grid = $("wall-grid");
  grid.innerHTML = "";
  grid.className = `wall-grid grid-${state.wallGrid}`;
  document.querySelectorAll("#wall-density button").forEach((b) => {
    b.classList.toggle("is-active", Number(b.dataset.grid) === state.wallGrid);
  });
  const limit = state.wallGrid * state.wallGrid;
  const ordered = [...state.cameras].sort((a, b) => {
    if ((a.feed_state === "LIVE") !== (b.feed_state === "LIVE")) return a.feed_state === "LIVE" ? -1 : 1;
    if (!!a.frame_available !== !!b.frame_available) return a.frame_available ? -1 : 1;
    if ((a.tier === "spatial_radar") !== (b.tier === "spatial_radar")) return a.tier === "spatial_radar" ? 1 : -1;
    return a.name.localeCompare(b.name);
  }).slice(0, limit);

  for (const cam of ordered) {
    const cell = document.createElement("div");
    cell.className = "wall-cell";
    cell.dataset.cameraId = cam.id;
    const source = cam.feed_state === "LIVE" ? "live" : "archive";
    cell.innerHTML = `
      <div class="wall-cell-head">
        <span class="wall-cell-name">${escapeHtml(cam.name)}</span>
        <span class="source-badge ${source === "live" ? "is-live" : "is-archive"} is-mini">${source === "live" ? "LIVE" : "ARCHIVE"}</span>
      </div>
      <img alt="${escapeHtml(cam.name)} frame" />
      <canvas></canvas>
      <div class="wall-empty is-hidden">NO CACHED FRAME</div>
      <div class="wall-cell-foot">
        <span class="live-count" data-role="live">0 live</span>
        <span class="archive-count" data-role="hist">0 hist</span>
        <span>${escapeHtml(cam.resolution || "")}</span>
      </div>
    `;
    grid.appendChild(cell);
    const viewer = new CameraViewer({
      img: cell.querySelector("img"),
      canvas: cell.querySelector("canvas"),
      empty: cell.querySelector(".wall-empty"),
      badge: cell.querySelector(".source-badge"),
      compact: true,
    });
    const crowd = state.crowdByCam.get(cam.id);
    viewer.setCamera(cam, { tracks: cameraTracks(cam.id), crowd });
    viewer.start(cam.feed_state === "LIVE" ? 1600 : 2400);
    state.wallViewers.push({ cameraId: cam.id, viewer });
    if (crowd) {
      cell.querySelector('[data-role="live"]').textContent = `${crowd.live.total} live`;
      cell.querySelector('[data-role="hist"]').textContent = `${crowd.history.total} hist`;
    }
    cell.addEventListener("click", () => {
      closeWall();
      openCamera(cam.id);
    });
  }
}

function applyAlerts(payload, fresh = []) {
  state.alerts = payload;
  renderAlerts(payload, {
    onToggle: async (id, enabled) => {
      try {
        await api.alertUpdate(id, { enabled });
        await refreshAlerts();
      } catch (err) { toast(`rule update failed: ${err.message}`); }
    },
    onSave: async (id, patch) => {
      try {
        await api.alertUpdate(id, patch);
        await refreshAlerts();
        toast("rule updated");
      } catch (err) { toast(`rule update failed: ${err.message}`); }
    },
    onTest: async (id) => {
      try {
        const res = await api.alertTest(id);
        await refreshAlerts();
        toast(`TEST · ${res.event.rule_name}`, 3200, true);
      } catch (err) { toast(`rule test failed: ${err.message}`); }
    },
    onDelete: async (id) => {
      try {
        await api.alertDelete(id);
        await refreshAlerts();
        toast("rule removed");
      } catch (err) { toast(`rule delete failed: ${err.message}`); }
    },
  });
  const badge = $("alert-badge");
  if (badge) {
    badge.textContent = String(Math.min(99, payload?.events?.length || 0));
    if (fresh.length) {
      badge.classList.add("is-hot");
      setTimeout(() => badge.classList.remove("is-hot"), 8000);
    }
  }
  for (const event of fresh) {
    toast(`ALERT · ${event.message}`, 4200, true);
  }
}

async function refreshAlerts() {
  try {
    const payload = await api.alerts();
    applyAlerts(payload, []);
  } catch (err) {
    console.warn("alerts refresh failed", err);
  }
}

function openAlertsDrawer() {
  $("alerts-drawer").classList.remove("is-hidden");
  refreshAlerts();
}

function closeAlertsDrawer() {
  $("alerts-drawer").classList.add("is-hidden");
}

function closeTopLayer() {
  if (state.wallOpen) return closeWall();
  if (!$("alerts-drawer").classList.contains("is-hidden")) return closeAlertsDrawer();
  if (!$("anomaly-panel").classList.contains("is-hidden")) return openAnomalies();
  if (!$("trajectory-panel").classList.contains("is-hidden")) {
    state.trajectorySelected = null;
    $("trajectory-panel").classList.add("is-hidden");
    $("btn-trajectories").classList.remove("is-on");
    radar.clearTrace();
    radar.highlightSearch([]);
    return;
  }
  if (state.inspectorId) return closeInspector();
  hideDetail();
  hideResults();
  radar.highlightSearch([]);
}

function bind() {
  $("cluster-switch").addEventListener("click", (event) => {
    const btn = event.target.closest(".cluster-btn");
    if (btn) loadCluster(btn.dataset.cluster);
  });

  $("search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runSearch($("search-input").value);
  });
  document.querySelectorAll("#search-chips button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("search-input").value = btn.dataset.q;
      runSearch(btn.dataset.q);
    });
  });
  document.querySelectorAll("#mode-tabs button").forEach((btn) => {
    btn.addEventListener("click", () => setSearchMode(btn.dataset.mode));
  });
  document.querySelectorAll("#window-tabs button").forEach((btn) => {
    btn.addEventListener("click", () => setSearchWindow(btn.dataset.window));
  });
  $("search-sort").addEventListener("change", (e) => setSearchSort(e.target.value));

  $("detail-close").addEventListener("click", () => {
    hideDetail();
    radar.clearTrace();
  });
  $("results-close").addEventListener("click", hideResults);

  $("toggle-fov").addEventListener("change", (e) => radar.toggleLayer("fov", e.target.checked));
  $("toggle-heat").addEventListener("change", (e) => toggleHeat(e.target.checked));
  $("toggle-handoff").addEventListener("change", (e) => radar.toggleLayer("handoff", e.target.checked));
  $("toggle-traj").addEventListener("change", (e) => toggleTrajectories(e.target.checked));
  $("toggle-labels").addEventListener("change", (e) => radar.toggleLayer("labels", e.target.checked));

  $("btn-heat").addEventListener("click", () => toggleHeat());
  $("btn-buildings").addEventListener("click", () => toggleBuildings());
  $("btn-wall").addEventListener("click", openWall);
  $("btn-trajectories").addEventListener("click", () => toggleTrajectories());
  $("btn-anomalies").addEventListener("click", openAnomalies);
  $("btn-alerts").addEventListener("click", openAlertsDrawer);
  $("alerts-close").addEventListener("click", closeAlertsDrawer);
  $("wall-close").addEventListener("click", closeWall);
  $("trajectory-close").addEventListener("click", () => {
    state.trajectorySelected = null;
    $("trajectory-panel").classList.add("is-hidden");
    $("btn-trajectories").classList.remove("is-on");
    radar.clearTrace();
  });
  $("anomaly-close").addEventListener("click", openAnomalies);
  document.querySelectorAll("#wall-density button").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.wallGrid = Number(btn.dataset.grid);
      buildWall();
    });
  });

  $("rule-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const type = $("rule-type").value;
    const payload = {
      name: $("rule-name").value.trim() || "Custom rule",
      type,
      threshold: Math.max(1, Number($("rule-threshold").value || 1)),
      class_name: $("rule-class").value,
      camera_id: $("rule-camera").value.trim() || "all",
      query: $("rule-query").value.trim() || null,
    };
    try {
      await api.alertCreate(payload);
      await refreshAlerts();
      toast("rule added");
    } catch (err) {
      toast(`rule add failed: ${err.message}`);
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const tag = (event.target?.tagName || "").toLowerCase();
    const typing = tag === "input" || tag === "textarea" || tag === "select";
    if (event.key === "Escape") {
      if (typing) {
        event.target.blur();
        return;
      }
      closeTopLayer();
      return;
    }
    if (typing) return;
    const key = event.key.toLowerCase();
    if (event.key === "/") {
      event.preventDefault();
      $("search-input").focus();
    } else if (key === "l") {
      event.preventDefault();
      toggleLiveOnly();
    } else if (event.key === "3") {
      event.preventDefault();
      toggleBuildings();
    } else if (key === "h") {
      event.preventDefault();
      toggleHeat();
    } else if (key === "g") {
      event.preventDefault();
      openWall();
    } else if (key === "t") {
      event.preventDefault();
      toggleTrajectories();
    } else if (key === "a") {
      event.preventDefault();
      openAnomalies();
    } else if (/^[1-9]$/.test(event.key)) {
      const index = Number(event.key) - 1;
      const cluster = state.clusters[index];
      if (cluster) {
        event.preventDefault();
        loadCluster(cluster.id);
      }
    }
  });
}

async function boot() {
  initInspector();
  bind();
  setInterval(clock, 1000);
  clock();
  try {
    const [clusters, health] = await Promise.all([api.clusters(), api.health()]);
    state.clusters = clusters.clusters || [];
    renderClusterSwitcher(state.clusters, clusters.default, loadCluster);
    const live = health.live?.enabled ? ` + ${health.live.cameras.length} live DOT` : "";
    $("mode-label").textContent = `REPLAY${live}`;
    await loadCluster(clusters.default || "shinjuku");
    await refreshAlerts();
    alertFeed.connect();
  } catch (err) {
    console.error(err);
    toast(`boot failed: ${err.message}`, 6000);
  }

  setInterval(refreshCrowd, 5000);
  setInterval(refreshAnomalies, 6000);
  setInterval(() => {
    const panel = $("trajectory-panel");
    if (!panel.classList.contains("is-hidden") && !state.trajectorySelected) {
      refreshTrajectories();
    }
  }, 10000);

  // Safety net: if the socket is silent for >6 s, poll the REST snapshot.
  setInterval(async () => {
    if (Date.now() - state.lastMessageAt < 6000) return;
    try {
      const snap = await api.tracks(state.cluster);
      applySnapshot(snap);
    } catch (err) { /* offline */ }
  }, 3000);
}

boot();
