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
  const cams = snap.cameras || [];
  $("stat-cams").textContent = `${cams.filter((c) => c.online !== false).length}/${cams.length}`;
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
