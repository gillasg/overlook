import { paintBadge } from "./viewer.js";

const $ = (id) => document.getElementById(id);

export function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export function relativeAge(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value < 0) return "";
  if (value < 60) return `${Math.round(value)}s ago`;
  if (value < 3600) return `${Math.round(value / 60)}m ago`;
  if (value < 86400) return `${Math.round(value / 3600)}h ago`;
  return `${Math.round(value / 86400)}d ago`;
}

export function formatTimestamp(ts) {
  if (ts == null) return "";
  try {
    return new Date(Number(ts) * 1000).toLocaleString([], {
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  } catch (err) {
    return "";
  }
}

export function sourceBadge(source, { age = null, timestamp = null, mini = false } = {}) {
  const live = source === "live";
  const ageText = live ? relativeAge(age) : formatTimestamp(timestamp);
  return `<span class="source-badge ${live ? "is-live" : "is-archive"} ${mini ? "is-mini" : ""}">${live ? "LIVE" : "ARCHIVE"}</span>` +
    (ageText ? `<span class="mono muted source-age">${escapeHtml(ageText)}</span>` : "");
}

export function setStats(snap) {
  const s = snap?.stats || {};
  $("stat-active").textContent = s.active ?? "--";
  $("stat-live").textContent = s.live ?? "--";
  $("stat-persons").textContent = s.persons ?? "--";
  $("stat-vehicles").textContent = s.vehicles ?? "--";
  $("stat-entities").textContent = s.entities ?? "--";
  const traj = $("stat-traj");
  if (traj) traj.textContent = s.trajectories ?? 0;
  const cams = snap.cameras || [];
  $("stat-cams").textContent = `${cams.filter((c) => c.online !== false).length}/${cams.length}`;
}

export function renderClusterSwitcher(clusters, activeId, onSelect) {
  const el = $("cluster-switch");
  if (!el) return;
  el.innerHTML = "";
  const byCity = new Map();
  for (const cluster of clusters || []) {
    const city = cluster.city || "Other";
    if (!byCity.has(city)) byCity.set(city, []);
    byCity.get(city).push(cluster);
  }
  for (const [city, items] of byCity) {
    const label = document.createElement("span");
    label.className = "cluster-city";
    label.textContent = city.toUpperCase();
    el.appendChild(label);
    for (const cluster of items) {
      const btn = document.createElement("button");
      const active = cluster.id === activeId;
      btn.className = `cluster-btn ${active ? "is-active" : ""}`;
      btn.dataset.cluster = cluster.id;
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(active));
      const short = String(cluster.name || cluster.id).split(" / ")[0].toUpperCase();
      btn.innerHTML = `${escapeHtml(short)}<span class="cluster-count">${cluster.camera_count ?? ""}</span>`;
      btn.addEventListener("click", () => onSelect(cluster.id));
      el.appendChild(btn);
    }
  }
}

export function renderClusterMeta(meta) {
  const el = $("cluster-meta");
  if (!el || !meta) return;
  const cams = meta.cameras || [];
  const operators = [...new Set(cams.map((c) => c.operator).filter(Boolean))];
  const verified = cams.filter((c) => c.feed_verified_live).length;
  const calibrated = cams.filter((c) => c.calibration?.verified).length;
  const geometry = calibrated === cams.length && cams.length
    ? "landmark-calibrated"
    : "pose-derived · unverified";
  el.textContent =
    `${meta.city || ""} · ${cams.length} cams · ${verified} verified-live feeds · ` +
    `${meta.corridor_m ?? "?"} m · geometry ${geometry} · ${operators.slice(0, 3).join(" / ")}`;
}

export function renderTrajectories(data, handlers = {}) {
  const body = $("trajectory-body");
  if (!body) return;
  const list = data?.trajectories || [];
  if (!list.length) {
    body.innerHTML = `<div class="traj-empty">No multi-camera trajectories in this cluster yet. The graph needs two tracks crossing adjacent fields with a plausible travel time.</div>`;
    return;
  }
  const counts = data.counts || {};
  body.innerHTML = `<div class="traj-summary mono">${counts.total ?? list.length} candidates · ${counts.live ?? 0} live · ${counts.archive ?? 0} archive · travel-time + appearance gate</div>`;
  for (const trajectory of list) {
    const live = trajectory.source === "live";
    const card = document.createElement("button");
    card.type = "button";
    card.className = `traj-card ${live ? "is-live" : "is-archive"}`;
    card.dataset.trajectory = trajectory.entity_id;
    card.innerHTML = `
      <div class="traj-top">
        ${sourceBadge(trajectory.source, { mini: true })}
        <span class="traj-class">${escapeHtml(trajectory.class_name || "object")}</span>
        <span class="traj-count">${(trajectory.cameras || []).length} cams</span>
      </div>
      <div class="traj-route">${escapeHtml((trajectory.nodes || []).map((n) => n.camera_name || n.camera_id).join(" → "))}</div>
      <div class="traj-meta mono">${Number(trajectory.distance_m || 0).toFixed(0)} m · ${Number(trajectory.travel_s || 0).toFixed(1)} s · ${escapeHtml(trajectory.match || "travel-time")}</div>
    `;
    card.addEventListener("click", () => handlers.onSelect?.(trajectory));
    body.appendChild(card);
  }
}

export function renderTrajectoryDetail(trajectory, handlers = {}) {
  const panel = $("trajectory-panel");
  const body = $("trajectory-body");
  if (!panel || !body || !trajectory) return;
  const live = trajectory.source === "live";
  paintBadge($("trajectory-badge"), live ? "live" : "archive");
  const nodes = trajectory.nodes || [];
  const handoffs = trajectory.handoffs || [];
  body.innerHTML = `
    <div class="traj-detail-head">
      <h3 class="track-title">${escapeHtml(trajectory.class_name || "object")} trajectory</h3>
      <div class="track-sub">${escapeHtml(trajectory.entity_id)} · ${escapeHtml(trajectory.match || "travel-time")} · ${escapeHtml(trajectory.appearance || "unavailable")}</div>
    </div>
    <div class="kv"><span class="k">CAMERAS</span><span class="v">${nodes.length}</span></div>
    <div class="kv"><span class="k">DISTANCE</span><span class="v">${Number(trajectory.distance_m || 0).toFixed(0)} m</span></div>
    <div class="kv"><span class="k">TRAVEL</span><span class="v">${Number(trajectory.travel_s || 0).toFixed(1)} s</span></div>
    <div class="kv"><span class="k">MEAN SPEED</span><span class="v">${trajectory.mean_speed_mps == null ? (trajectory.overlap ? "overlap / simultaneous" : "simultaneous") : Number(trajectory.mean_speed_mps).toFixed(2) + " m/s"}</span></div>
    <div class="panel-title small">HANDOFF TIMELINE</div>
    <div class="handoff-timeline">
      ${handoffs.map((h) => `
        <div class="handoff-card ${live ? "is-live" : "is-archive"}">
          <div class="handoff-top"><span>${escapeHtml(h.from_camera_name || h.from_camera)}</span><span class="handoff-arrow">→</span><span>${escapeHtml(h.to_camera_name || h.to_camera)}</span></div>
          <div class="handoff-meta mono">${Number(h.gap_s || 0).toFixed(1)} s gap · ${Number(h.distance_m || 0).toFixed(0)} m${h.speed_mps == null ? "" : ` · ${Number(h.speed_mps).toFixed(1)} m/s`}${h.appearance_score == null ? "" : ` · appearance ${Number(h.appearance_score).toFixed(2)}`}</div>
        </div>`).join("") || `<div class="meta muted">single node</div>`}
    </div>
    <div class="panel-title small">STOPS</div>
    <div class="path-list">
      ${nodes.map((n) => `
        <div class="path-node ${live ? "is-live" : "is-archive"}">
          <div class="cam">${escapeHtml(n.camera_name || n.camera_id)}</div>
          <div class="meta">${Number(n.enter_lat).toFixed(5)}, ${Number(n.enter_lon).toFixed(5)} · ${escapeHtml(n.crop || "no crop")}</div>
          <button class="mini-btn" type="button" data-cam="${escapeHtml(n.camera_id)}">OPEN</button>
        </div>`).join("")}
    </div>
  `;
  body.querySelectorAll("[data-cam]").forEach((btn) => {
    btn.addEventListener("click", () => handlers.onOpenCamera?.(btn.dataset.cam));
  });
  panel.classList.remove("is-hidden");
}

export function renderAnomalies(data, handlers = {}) {
  const body = $("anomaly-body");
  const stateEl = $("anomaly-state");
  if (!body) return;
  if (stateEl) {
    stateEl.textContent = data?.enabled
      ? `${data.samples ?? 0} samples · z≥${data.z_threshold ?? "?"}`
      : "live overlay off";
  }
  const anomalies = data?.anomalies || [];
  if (!data?.enabled) {
    body.innerHTML = `<div class="traj-empty">The baseline engine only counts live overlay detections. Enable the live overlay (<span class="mono">OVERLOOK_LIVE=1</span>) to arm it — replay footage is never used.</div>`;
    return;
  }
  const baselineRows = (data.cameras || []).slice(0, 6);
  const watchlist = body.querySelector("#watchlist-input")?.value || "fire truck, sudden crowd surge";
  body.innerHTML = `
    <div class="traj-summary mono">${anomalies.length} flagged · window ${data.window} · min ${data.min_samples} samples</div>
    <input id="watchlist-input" class="watchlist-input" placeholder="watchlist: fire truck, sudden crowd surge" value="${escapeHtml(watchlist)}" />
    ${anomalies.length ? anomalies.map((a) => `
      <div class="anomaly-row ${a.kind === "spike" ? "is-spike" : "is-drop"}">
        <div class="anomaly-top">
          <span class="anomaly-kind">${escapeHtml(a.kind.toUpperCase())}</span>
          <span class="anomaly-z mono">${a.z > 0 ? "+" : ""}${Number(a.z).toFixed(1)}σ</span>
        </div>
        <div class="anomaly-name">${escapeHtml(a.camera_name || a.camera_id)}</div>
        <div class="anomaly-msg">${escapeHtml(a.message)}</div>
        <button class="mini-btn" type="button" data-triage="${escapeHtml(a.camera_id)}">TRIAGE</button>
      </div>`).join("") : `<div class="traj-empty">No z-score breach right now. Baselines warm up after ${data.min_samples} live samples.</div>`}
    <div class="panel-title small">ROLLING BASELINE</div>
    ${baselineRows.map((c) => `
      <div class="baseline-row mono">
        <span>${escapeHtml(c.name || c.camera_id)}</span>
        <span>μ ${Number(c.mean).toFixed(1)} · σ ${Number(c.std).toFixed(1)} · n ${c.samples}</span>
      </div>`).join("") || `<div class="meta muted">no live camera samples yet</div>`}
  `;
  body.querySelectorAll("[data-triage]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const watchlist = body.querySelector("#watchlist-input")?.value || "";
      handlers.onTriage?.(btn.dataset.triage, watchlist);
    });
  });
}

export function renderCameraList(cameras, onSelect, crowdByCam = new Map()) {
  const list = $("camera-list");
  list.innerHTML = "";
  $("camera-count").textContent = `${cameras.filter((c) => c.online !== false).length}/${cameras.length}`;
  const sorted = [...cameras].sort((a, b) => {
    if ((a.feed_state === "LIVE") !== (b.feed_state === "LIVE")) return a.feed_state === "LIVE" ? -1 : 1;
    if (!!a.frame_available !== !!b.frame_available) return a.frame_available ? -1 : 1;
    if ((a.tier === "spatial_radar") !== (b.tier === "spatial_radar")) return a.tier === "spatial_radar" ? 1 : -1;
    return a.name.localeCompare(b.name);
  });
  for (const cam of sorted) {
    const live = cam.feed_state === "LIVE";
    const row = document.createElement("div");
    row.className = "camera-row";
    row.dataset.cameraId = cam.id;
    const crowd = crowdByCam.get(cam.id);
    const spark = crowd?.trend?.length ? cameraSparkline(crowd.trend) : "";
    const delta = crowd?.delta_pct;
    const counts = crowd
      ? `<span class="live-count">LIVE ${crowd.live.total}</span> <span class="archive-count">HIST ${crowd.history.total}</span>` +
        (delta != null ? ` <span class="crowd-delta ${delta >= 0 ? "is-up" : "is-down"}">${delta > 0 ? "+" : ""}${delta}%</span>` : "") + spark
      : escapeHtml(cam.operator || "");
    row.innerHTML = `
      <span class="camera-dot ${live ? "is-live" : ""}"></span>
      <div>
        <div class="camera-name">${escapeHtml(cam.name)}</div>
        <div class="camera-meta">${counts}</div>
      </div>
      <span class="camera-side">
        <span class="source-badge ${live ? "is-live" : "is-archive"} is-mini">${live ? "LIVE" : "ARCHIVE"}</span>
        <span class="camera-res">${escapeHtml(cam.resolution || "")}</span>
      </span>
    `;
    row.addEventListener("click", () => onSelect(cam));
    list.appendChild(row);
  }
}

export function markActiveCamera(cameraId) {
  document.querySelectorAll("#camera-list .camera-row").forEach((row) => {
    row.classList.toggle("is-active", row.dataset.cameraId === cameraId);
  });
}

export function renderTrackDetail(detail, handlers = {}) {
  const panel = $("detail-panel");
  const body = $("detail-body");
  $("detail-class").textContent = (detail.class_name || "--").toUpperCase();
  $("detail-class").style.color = detail.class_name === "person" ? "var(--cyan)" : "var(--amber)";
  const entity = detail.entity;
  const live = detail.source === "live";
  const crop = detail.crop
    ? (String(detail.crop).startsWith("/") ? String(detail.crop) : `/${detail.crop}`)
    : live ? `/api/cameras/${encodeURIComponent(detail.camera_id)}/frame` : "";
  const path = detail.path || [];
  const entityScore = entity ? `${Math.round((entity.cosine ?? entity.score) * 100)}% similarity` : (live ? "live overlay only" : "single camera");
  const stamp = live ? relativeAge(detail.age_s) : formatTimestamp(detail.timestamp);
  body.innerHTML = `
    <div class="detail-source">${sourceBadge(detail.source || "archive", { age: detail.age_s, timestamp: detail.timestamp })}</div>
    <h3 class="track-title">${escapeHtml(detail.class_name)}</h3>
    <div class="track-sub">${escapeHtml(detail.id)}${stamp ? ` · ${escapeHtml(stamp)}` : ""}</div>
    ${crop ? `<img class="track-crop" src="${crop}" alt="${escapeHtml(detail.class_name)} crop" />` : ""}
    <div class="kv"><span class="k">CAMERA</span><span class="v">${escapeHtml(detail.camera_name || detail.camera_id)}</span></div>
    <div class="kv"><span class="k">POSITION</span><span class="v">${Number(detail.lat).toFixed(6)}, ${Number(detail.lon).toFixed(6)}</span></div>
    <div class="kv"><span class="k">DURATION</span><span class="v">${Number(detail.duration || 0).toFixed(1)} s</span></div>
    <div class="kv"><span class="k">CONFIDENCE</span><span class="v">${(Number(detail.confidence || 0) * 100).toFixed(0)}%</span></div>
    <div class="kv"><span class="k">ENTITY</span><span class="v">${escapeHtml(detail.entity_id)} · ${escapeHtml(entityScore)}</span></div>
    ${entity ? `<div class="kv"><span class="k">HANDOFF</span><span class="v">${Number(entity.distance_m || 0).toFixed(1)} m · ${Number(entity.dt_s || 0).toFixed(2)} s · ${escapeHtml(entity.label || "candidate")}</span></div>` : ""}
    <div class="detail-actions">
      <button class="mini-btn" id="detail-open-camera" type="button">OPEN CAMERA FEED</button>
    </div>
    <div class="panel-title small">CROSS-CAMERA PATH</div>
    <div class="path-list">
      ${path.length ? path.map((p) => `
        <div class="path-node ${live ? "" : "is-archive"}">
          <div class="cam">${escapeHtml(p.camera_name)}</div>
          <div class="meta">${Number(p.lat).toFixed(6)}, ${Number(p.lon).toFixed(6)} · ${Number(p.duration || 0).toFixed(1)} s · ${(Number(p.confidence || 0) * 100).toFixed(0)}%</div>
        </div>`).join("") : `<div class="meta muted">one camera only</div>`}
    </div>
  `;
  $("detail-open-camera")?.addEventListener("click", () => handlers.onOpenCamera?.(detail.camera_id));
  panel.classList.remove("is-hidden");
}

export function hideDetail() {
  $("detail-panel").classList.add("is-hidden");
}

export function renderSearchResults(data, handlers = {}) {
  const panel = $("results-panel");
  const body = $("results-body");
  panel.classList.remove("is-hidden");
  $("results-title").textContent = `SEARCH · “${data.query}”`;
  const results = data.results || [];
  const counts = data.counts || {};
  if (!results.length) {
    body.innerHTML = `<div class="results-summary">0 live · 0 archive · ${data.mode || "all"} / ${data.window || "all"}</div>
      <div class="result-row"><div class="result-meta">No ${escapeHtml(data.mode === "live" ? "live" : data.mode === "historical" ? "historical" : "")} matches. ${escapeHtml(data.error || "")}</div></div>`;
    return;
  }
  const max = Math.max(...results.map((r) => Number(r.score) || 0), 0.0001);
  body.innerHTML = `<div class="results-summary">${counts.total ?? results.length} matches · ${counts.live ?? 0} live · ${counts.archive ?? 0} archive · ${data.took_ms ?? "--"} ms</div>`;
  for (const r of results) {
    const live = r.source === "live";
    const row = document.createElement("div");
    row.className = `result-row ${live ? "is-live" : "is-archive"}`;
    const rel = Math.max(4, Math.round(((Number(r.score) || 0) / max) * 100));
    const thumb = r.crop
      ? (String(r.crop).startsWith("/") ? String(r.crop) : `/${r.crop}`)
      : `/api/cameras/${encodeURIComponent(r.camera_id)}/frame`;
    const when = live
      ? relativeAge(r.age_s)
      : formatTimestamp(r.timestamp);
    row.innerHTML = `
      <img class="result-thumb" src="${thumb}${thumb.includes("?") ? "&" : "?"}t=${Date.now()}" alt="${escapeHtml(r.class_name)} crop" loading="lazy" />
      <div>
        <div class="result-name">${escapeHtml(r.class_name)} ${sourceBadge(r.source, { age: r.age_s, timestamp: r.timestamp, mini: true })}</div>
        <div class="result-meta">${escapeHtml(r.camera_name || r.camera_id)} · ${escapeHtml(when)}</div>
        <div class="result-meta">${Number(r.lat).toFixed(5)}, ${Number(r.lon).toFixed(5)}</div>
        ${(r.match_reasons || []).length ? `<div class="result-reasons mono">${escapeHtml((r.match_reasons || []).join(" · "))}</div>` : ""}
        <div class="score-bar"><i style="width:${rel}%"></i></div>
      </div>
      <div class="result-side">
        <div class="result-score">${(Number(r.score) || 0).toFixed(3)}</div>
        <button class="result-jump" type="button" data-cam="${escapeHtml(r.camera_id)}">OPEN CAM</button>
      </div>
    `;
    row.addEventListener("click", () => handlers.onSelect?.(r));
    row.querySelector(".result-jump")?.addEventListener("click", (event) => {
      event.stopPropagation();
      handlers.onOpenCamera?.(r.camera_id);
    });
    body.appendChild(row);
  }
}

export function hideResults() {
  $("results-panel").classList.add("is-hidden");
}

export function renderInspectorLinks(links) {
  const el = $("inspector-links");
  if (!el) return;
  const items = links || [];
  if (!items.length) {
    el.innerHTML = `<div class="link-row"><span class="muted">no matched appearances on this camera</span></div>`;
    return;
  }
  el.innerHTML = items.slice(0, 6).map((link) => `
    <div class="link-row">
      ${sourceBadge(link.source, { mini: true })}
      <span class="link-cams">${escapeHtml((link.cameras || []).join(" → "))}</span>
      <span class="link-meta">${Number(link.distance_m || 0).toFixed(0)} m · ${Number(link.travel_s || link.dt_s || 0).toFixed(1)} s</span>
    </div>`).join("");
}

function cameraSparkline(values) {
  const max = Math.max(1, ...values.map((v) => Number(v) || 0));
  const step = 100 / Math.max(1, values.length - 1);
  const points = values
    .map((v, i) => `${(i * step).toFixed(1)},${(100 - (Number(v) || 0) / max * 80).toFixed(1)}`)
    .join(" ");
  return `<svg class="sparkline" viewBox="0 0 100 100" preserveAspectRatio="none"><polyline points="${points}" /></svg>`;
}

export function toast(message, ms = 2600, isAlert = false) {
  const el = $("toast");
  el.textContent = message;
  el.classList.toggle("is-alert", !!isAlert);
  el.classList.add("show");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.remove("show"), ms);
}

export function setMode(label, status) {
  $("mode-label").textContent = label;
  const dot = document.querySelector(".live-dot");
  if (dot) {
    dot.style.background = status === "live" ? "#6fe6ff" : status === "degraded" ? "#ff7a9d" : "#ffc46b";
    dot.style.boxShadow = `0 0 10px ${dot.style.background}`;
  }
}

export function clock() {
  const d = new Date();
  $("clock").textContent = d.toLocaleTimeString([], { hour12: false });
}

export function renderAlerts(payload, handlers = {}) {
  const rules = payload?.rules || [];
  const events = payload?.events || [];
  const list = $("rules-list");
  if (list) {
    const editing = list.contains(document.activeElement);
    if (!editing) {
      list.innerHTML = rules.length
        ? rules.map((rule) => `
        <div class="rule-row" data-rule="${escapeHtml(rule.id)}">
          <div class="rule-top">
            <input type="checkbox" class="rule-toggle" data-act="toggle" ${rule.enabled ? "checked" : ""} />
            <span class="rule-name">${escapeHtml(rule.name)}</span>
            <span class="source-badge is-mini ${rule.enabled ? "is-live" : "is-archive"}">${escapeHtml(rule.type.replace("_", " "))}</span>
          </div>
          <div class="rule-sub">${escapeHtml(rule.class_name || "any")} · ${escapeHtml(rule.camera_id || "all cameras")} · limit ${rule.threshold}${rule.query ? ` · “${escapeHtml(rule.query)}”` : ""}</div>
          <div class="rule-actions">
            <input type="number" min="1" value="${rule.threshold}" data-role="threshold" title="Threshold" />
            <button type="button" data-act="save">SAVE</button>
            <button type="button" data-act="test">TEST</button>
            <button type="button" data-act="delete" class="is-danger">DEL</button>
          </div>
        </div>`).join("")
        : `<div class="rule-sub">No rules loaded.</div>`;
      list.querySelectorAll(".rule-row").forEach((row) => {
        const id = row.dataset.rule;
        row.querySelector('[data-act="toggle"]')?.addEventListener("change", (e) => handlers.onToggle?.(id, e.target.checked));
        row.querySelector('[data-act="save"]')?.addEventListener("click", () => {
          const value = Number(row.querySelector('[data-role="threshold"]').value || 1);
          handlers.onSave?.(id, { threshold: Math.max(1, value) });
        });
        row.querySelector('[data-act="test"]')?.addEventListener("click", () => handlers.onTest?.(id));
        row.querySelector('[data-act="delete"]')?.addEventListener("click", () => handlers.onDelete?.(id));
      });
    }
  }

  const eventList = $("alert-events");
  if (eventList) {
    eventList.innerHTML = events.length
      ? events.slice(0, 40).map((event) => `
        <div class="alert-event">
          <div class="evt-msg">${escapeHtml(event.message)}</div>
          <div class="evt-meta">${escapeHtml(event.rule_name)} · ${escapeHtml(formatTimestamp(event.timestamp))} · ${escapeHtml(event.label || "LIVE")}</div>
        </div>`).join("")
      : `<div class="rule-sub">No events yet. Rules evaluate against the live overlay every 2 s.</div>`;
  }

  const liveCount = $("alerts-live-count");
  if (liveCount) liveCount.textContent = `${payload?.counts?.enabled ?? 0} ARMED`;
  renderTicker(events);
}

export function renderTicker(events) {
  const ticker = $("event-ticker");
  if (!ticker) return;
  if (!events || !events.length) {
    ticker.innerHTML = `<span class="tick-event">monitoring watchlist · no events yet</span>`;
    return;
  }
  ticker.innerHTML = events.slice(0, 8).map((event) => {
    const time = new Date(Number(event.timestamp) * 1000).toLocaleTimeString([], { hour12: false });
    return `<span class="tick-event ${event.test ? "" : "is-hot"}">${time} · ${escapeHtml(event.message)}</span>`;
  }).join("");
}
