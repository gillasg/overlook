import { api } from "./api.js";

const LIVE = "#6fe6ff";
const ARCHIVE = "#ffc46b";
const INK = "rgba(4,7,13,0.82)";

export function shortTrackId(id) {
  const text = String(id || "");
  const parts = text.split(":");
  return parts[parts.length - 1] || text;
}

export function paintBadge(el, source, ageS = null) {
  if (!el) return;
  const live = source === "live";
  el.textContent = live ? (ageS != null ? `LIVE · ${Math.round(ageS)}s` : "LIVE") : "ARCHIVE";
  el.classList.toggle("is-live", live);
  el.classList.toggle("is-archive", !live);
}

export class CameraViewer {
  constructor({ img, canvas, empty, badge, name, meta, telemetry, detections, compact = false }) {
    this.img = img;
    this.canvas = canvas;
    this.empty = empty;
    this.badge = badge;
    this.nameEl = name;
    this.metaEl = meta;
    this.telemetryEl = telemetry;
    this.detectionsEl = detections;
    this.compact = compact;
    this.cam = null;
    this.tracks = [];
    this.crowdRow = null;
    this.feed = null;
    this.loaded = false;
    this.timer = null;
    this.imageTimer = null;
    this.img?.addEventListener("load", () => {
      this.loaded = true;
      this.empty?.classList.add("is-hidden");
      this.draw();
    });
    this.img?.addEventListener("error", () => {
      this.loaded = false;
      this.empty?.classList.remove("is-hidden");
      this.draw();
    });
  }

  setCamera(cam, { tracks = [], crowd = null, feed = null } = {}) {
    this.cam = cam;
    this.tracks = tracks;
    this.crowdRow = crowd;
    this.feed = feed;
    if (!cam) return;
    const source = cam.feed_state === "LIVE" ? "live" : "archive";
    paintBadge(this.badge, source, cam.last_frame_age_s);
    if (this.nameEl) this.nameEl.textContent = cam.name;
    if (this.metaEl) {
      this.metaEl.textContent = `${cam.operator || "public feed"} · ${cam.resolution || ""} · ${cam.cluster_name || cam.cluster || ""}`;
    }
    this.renderTelemetry();
    this.renderDetections();
    this.refreshImage();
  }

  setTracks(tracks) {
    this.tracks = tracks || [];
    this.renderDetections();
    if (this.loaded) this.draw();
  }

  updateMeta(cam, crowd = undefined) {
    if (!cam) return;
    this.cam = cam;
    if (crowd !== undefined) this.crowdRow = crowd;
    const source = cam.feed_state === "LIVE" ? "live" : "archive";
    paintBadge(this.badge, source, cam.last_frame_age_s);
    this.renderTelemetry();
  }

  setCrowd(row) {
    this.crowdRow = row;
    this.renderTelemetry();
  }

  setFeed(feed) {
    this.feed = feed;
    paintBadge(this.badge, feed?.badge === "LIVE" ? "live" : "archive", feed?.age_s);
  }

  renderTelemetry() {
    if (!this.telemetryEl || !this.cam) return;
    const live = (this.crowdRow?.live?.total ?? this.tracks.filter((t) => t.is_live).length);
    const hist = this.crowdRow?.history?.total ?? this.tracks.filter((t) => !t.is_live).length;
    const source = this.cam?.feed_state === "LIVE" ? "live" : "archive";
    const age = source === "live"
      ? this.cam?.last_frame_age_s
      : (this.feed?.age_s ?? this.cam?.last_frame_age_s);
    const cells = [
      ["STATUS", this.cam.feed_state || "ARCHIVE", source],
      ["RESOLUTION", this.cam.resolution || "--", ""],
      ["FPS", String(this.cam.fps ?? "--"), ""],
      ["LATENCY", this.cam.latency_ms != null ? `${Math.round(this.cam.latency_ms)} ms` : "--", ""],
      ["FRAME AGE", age != null ? `${Math.round(age)} s` : (this.feed?.age_s != null ? `${Math.round(this.feed.age_s)} s` : "--"), source],
      ["CROWD", `${live} live / ${hist} hist`, live ? "live" : "archive"],
    ];
    const trend = this.crowdRow?.trend || [];
    const delta = this.crowdRow?.delta_pct;
    if (trend.length) {
      cells.push(["TREND", `${sparkline(trend)} ${delta != null ? `${delta > 0 ? "+" : ""}${delta}%` : ""}`, ""]);
    }
    this.telemetryEl.innerHTML = cells
      .map(([label, value, cls]) => `<div${label === "TREND" ? ' style="grid-column: span 3"' : ""}><label>${label}</label><span class="${cls === "live" ? "" : cls === "archive" ? "is-archive" : ""}">${label === "TREND" ? value : escapeHtml(value)}</span></div>`)
      .join("");
  }

  renderDetections() {
    if (!this.detectionsEl) return;
    const rows = this.tracks.filter((t) => t.bbox);
    if (!rows.length) {
      this.detectionsEl.innerHTML = `<div class="det-row"><span class="det-dot"></span><span class="det-class muted">no active detections</span><span class="det-meta">STANDBY</span></div>`;
      return;
    }
    this.detectionsEl.innerHTML = rows
      .slice(0, 24)
      .map((t) => {
        const live = t.is_live || t.source === "live";
        return `<div class="det-row ${live ? "is-live" : ""}">
          <span class="det-dot"></span>
          <span class="det-class">${escapeHtml(t.class_name)} <span class="det-meta">#${escapeHtml(shortTrackId(t.id))}</span></span>
          <span class="det-conf">${Math.round((t.confidence || 0) * 100)}%</span>
        </div>`;
      })
      .join("");
  }

  refreshImage() {
    if (!this.cam) return;
    const index = this.feed?.index ?? null;
    const base = api.frameUrl(this.cam.id, index);
    const sep = base.includes("?") ? "&" : "?";
    this.img.src = `${base}${sep}t=${Date.now()}`;
  }

  start(intervalMs = 1600) {
    this.stop();
    this.imageTimer = setInterval(() => this.refreshImage(), intervalMs);
  }

  stop() {
    if (this.imageTimer) clearInterval(this.imageTimer);
    this.imageTimer = null;
  }

  destroy() {
    this.stop();
  }

  draw() {
    const canvas = this.canvas;
    const img = this.img;
    if (!canvas || !img) return;
    const w = img.naturalWidth || img.width || 640;
    const h = img.naturalHeight || img.height || 360;
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    const parent = canvas.parentElement;
    if (parent) {
      const cw = parent.clientWidth || w;
      const ch = parent.clientHeight || h;
      const scale = Math.min(cw / w, ch / h) || 1;
      canvas.style.inset = "auto";
      canvas.style.width = `${w * scale}px`;
      canvas.style.height = `${h * scale}px`;
      canvas.style.left = `${Math.max(0, (cw - w * scale) / 2)}px`;
      canvas.style.top = `${Math.max(0, (ch - h * scale) / 2)}px`;
    }
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    if (!this.loaded) return;

    const source = this.cam?.feed_state === "LIVE" ? "live" : "archive";
    const color = source === "live" ? LIVE : ARCHIVE;
    const base = Math.max(11, Math.min(26, w / 90));
    ctx.font = `500 ${base}px "IBM Plex Mono", monospace`;
    ctx.textBaseline = "top";

    const pill = (text, x, y, fill, fg) => {
      const pad = Math.max(5, base * 0.4);
      const tw = ctx.measureText(text).width;
      ctx.fillStyle = fill;
      ctx.fillRect(x, y, tw + pad * 2, base + pad);
      ctx.fillStyle = fg;
      ctx.fillText(text, x + pad, y + pad * 0.5);
      return tw + pad * 2;
    };

    if (!this.compact) {
      pill(source === "live" ? "LIVE" : "ARCHIVE", 10, 10, color, "#04070d");
      const telemetry = `${this.cam?.resolution || `${w}x${h}`}  ${this.cam?.fps ?? "--"} FPS`;
      const tw = ctx.measureText(telemetry).width;
      pill(telemetry, Math.max(10, w - tw - 24), 10, INK, color);
    }

    const tracks = this.tracks.filter((t) => t.bbox && (t.is_live || t.active));
    for (const t of tracks) {
      const fs = t.frame_size || [w, h];
      const sx = w / Math.max(1, fs[0] || w);
      const sy = h / Math.max(1, fs[1] || h);
      let [x1, y1, x2, y2] = t.bbox.map(Number);
      [x1, x2] = [Math.min(x1, x2) * sx, Math.max(x1, x2) * sx];
      [y1, y2] = [Math.min(y1, y2) * sy, Math.max(y1, y2) * sy];
      if (x2 - x1 < 2 || y2 - y1 < 2) continue;
      const tone = (t.is_live || t.source === "live") ? LIVE : ARCHIVE;
      ctx.strokeStyle = tone;
      ctx.lineWidth = Math.max(1, base / 9);
      ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      const arm = Math.max(4, Math.min(14, (x2 - x1) / 5));
      ctx.beginPath();
      for (const [cx, cy] of [[x1, y1], [x2, y1], [x1, y2], [x2, y2]]) {
        ctx.moveTo(cx, cy);
        ctx.lineTo(cx + (cx === x1 ? arm : -arm), cy);
        ctx.moveTo(cx, cy);
        ctx.lineTo(cx, cy + (cy === y1 ? arm : -arm));
      }
      ctx.stroke();
      const mx = (x1 + x2) / 2;
      const my = (y1 + y2) / 2;
      ctx.beginPath();
      ctx.moveTo(mx - arm * 0.65, my);
      ctx.lineTo(mx + arm * 0.65, my);
      ctx.moveTo(mx, my - arm * 0.65);
      ctx.lineTo(mx, my + arm * 0.65);
      ctx.stroke();
      const label = `${t.class_name} #${shortTrackId(t.id)} ${Math.round((t.confidence || 0) * 100)}%`;
      const ly = Math.max(0, y1 - base - 6);
      ctx.fillStyle = INK;
      const lw = ctx.measureText(label).width;
      ctx.fillRect(x1, ly, lw + 8, base + 4);
      ctx.fillStyle = tone;
      ctx.fillText(label, x1 + 4, ly + 2);
    }

    if (!tracks.length) {
      const cx = w / 2;
      const cy = h / 2;
      ctx.strokeStyle = "rgba(255,196,107,0.55)";
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(16, base * 2), 0, Math.PI * 2);
      ctx.moveTo(cx - base * 3, cy);
      ctx.lineTo(cx + base * 3, cy);
      ctx.moveTo(cx, cy - base * 3);
      ctx.lineTo(cx, cy + base * 3);
      ctx.stroke();
      ctx.fillStyle = ARCHIVE;
      const text = "NO ACTIVE DETECTIONS";
      const textW = ctx.measureText(text).width;
      ctx.fillText(text, cx - textW / 2, cy + base * 3.4);
    }

    const age = this.feed?.age_s ?? this.cam?.last_frame_age_s;
    if (!this.compact) {
      const stamp = source === "live" ? "LIVE FRAME" : `${age != null ? `${Math.round(age)}s CACHED` : "REPLAY FRAME"}`;
      const sw = ctx.measureText(stamp).width;
      pill(stamp, 10, Math.max(10, h - base - 22), INK, color);
      pill("OVERLOOK", Math.max(10, w - sw - 90), Math.max(10, h - base - 22), INK, "rgba(143,182,204,0.9)");
    }
  }
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function sparkline(values) {
  const max = Math.max(1, ...values.map((v) => Number(v) || 0));
  const step = 100 / Math.max(1, values.length - 1);
  const points = values
    .map((v, i) => `${(i * step).toFixed(1)},${(100 - (Number(v) || 0) / max * 82).toFixed(1)}`)
    .join(" ");
  return `<svg class="sparkline" viewBox="0 0 100 100" preserveAspectRatio="none"><polyline points="${points}" /></svg>`;
}

