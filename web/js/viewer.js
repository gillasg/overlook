import { api } from "./api.js";

const LIVE = "#3ddc97";
const ARCHIVE = "#c9a46a";

export function shortTrackId(id) {
  const parts = String(id || "").split(":");
  return parts[parts.length - 1] || String(id || "");
}

// Snapshot viewer: polls the one-JPEG frame proxy (never a re-broadcast stream),
// optionally draws real detection boxes, and can pin an archive frame index.
export class CameraViewer {
  constructor({ img, canvas, empty, onFrame }) {
    this.img = img;
    this.canvas = canvas;
    this.empty = empty;
    this.onFrame = onFrame;
    this.cam = null;
    this.tracks = [];
    this.overlay = true;
    this.index = null;
    this.loaded = false;
    this.timer = null;
    this.inflight = false;
    img.addEventListener("load", () => {
      this.inflight = false;
      this.loaded = true;
      empty.classList.add("is-hidden");
      this.draw();
      this.onFrame?.({ ok: true });
    });
    img.addEventListener("error", () => {
      this.inflight = false;
      this.loaded = false;
      empty.classList.remove("is-hidden");
      this.draw();
      this.onFrame?.({ ok: false, lastAvailableAt: this.cam?.last_available_at ?? null });
    });
  }

  setCamera(cam, tracks = []) {
    const changed = cam?.id !== this.cam?.id;
    this.cam = cam;
    this.tracks = tracks;
    if (changed) {
      this.index = null;
      this.loaded = false;
      this.img.removeAttribute("src");
      this.empty.classList.add("is-hidden");
      this.refresh();
    }
    this.draw();
  }

  setTracks(tracks) {
    this.tracks = tracks || [];
    this.draw();
  }

  setOverlay(on) {
    this.overlay = !!on;
    this.draw();
  }

  pinIndex(index) {
    this.index = index;
    this.refresh();
  }

  refresh() {
    if (!this.cam || this.inflight || document.hidden) return;
    this.inflight = true;
    const base = api.frameUrl(this.cam.id, this.index);
    this.img.src = `${base}${base.includes("?") ? "&" : "?"}t=${Date.now()}`;
  }

  start(ms = 1500) {
    this.stop();
    this.timer = setInterval(() => { if (this.index == null) this.refresh(); }, ms);
  }

  stop() {
    clearInterval(this.timer);
    this.timer = null;
  }

  draw() {
    const { canvas, img } = this;
    const w = img.naturalWidth || 640;
    const h = img.naturalHeight || 360;
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    if (!this.loaded || !this.overlay || this.index != null) return;
    const base = Math.max(11, Math.min(22, w / 70));
    ctx.font = `500 ${base}px "JetBrains Mono", ui-monospace, monospace`;
    ctx.textBaseline = "top";
    for (const t of this.tracks) {
      if (!t.bbox) continue;
      const fs = t.frame_size || [w, h];
      const sx = w / Math.max(1, fs[0]);
      const sy = h / Math.max(1, fs[1]);
      const [a, b, c, d] = t.bbox.map(Number);
      const x1 = Math.min(a, c) * sx;
      const x2 = Math.max(a, c) * sx;
      const y1 = Math.min(b, d) * sy;
      const y2 = Math.max(b, d) * sy;
      if (x2 - x1 < 2 || y2 - y1 < 2) continue;
      const tone = t.source === "live" ? LIVE : ARCHIVE;
      ctx.strokeStyle = tone;
      ctx.lineWidth = Math.max(1.5, base / 8);
      ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      const label = `${t.class_name} ${Math.round((t.confidence || 0) * 100)}%`;
      const lw = ctx.measureText(label).width + 8;
      const ly = Math.max(0, y1 - base - 5);
      ctx.fillStyle = "rgba(11,13,18,0.85)";
      ctx.fillRect(x1, ly, lw, base + 4);
      ctx.fillStyle = tone;
      ctx.fillText(label, x1 + 4, ly + 2);
    }
  }
}
