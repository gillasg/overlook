export const $ = (id) => document.getElementById(id);

export function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export function relativeAge(seconds) {
  const v = Number(seconds);
  if (seconds == null || !Number.isFinite(v) || v < 0) return "";
  if (v < 60) return `${Math.round(v)}s ago`;
  if (v < 3600) return `${Math.round(v / 60)}m ago`;
  if (v < 86400) return `${Math.round(v / 3600)}h ago`;
  return `${Math.round(v / 86400)}d ago`;
}

export function fmtTime(ts, withDate = true) {
  if (ts == null || !Number.isFinite(Number(ts))) return "";
  const opts = { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false };
  if (withDate) Object.assign(opts, { month: "short", day: "2-digit" });
  return new Date(Number(ts) * 1000).toLocaleString([], opts);
}

export const STATUS_TEXT = { live: "LIVE", degraded: "DEGRADED", archive: "ARCHIVE", offline: "OFFLINE", pending: "PENDING" };

export function statusPill(status, extra = "") {
  const s = STATUS_TEXT[status] ? status : "archive";
  return `<span class="pill s-${s}">${STATUS_TEXT[s]}${extra ? ` · ${escapeHtml(extra)}` : ""}</span>`;
}

export function sourcePill(source) {
  return statusPill(source === "live" ? "live" : "archive");
}

export function cropUrl(crop, cameraId) {
  if (crop) return String(crop).startsWith("/") ? String(crop) : `/${crop}`;
  return cameraId ? `/api/cameras/${encodeURIComponent(cameraId)}/frame` : "";
}

export function sparkline(values) {
  if (!values?.length) return "";
  const max = Math.max(1, ...values.map((v) => Number(v) || 0));
  const step = 100 / Math.max(1, values.length - 1);
  const pts = values.map((v, i) => `${(i * step).toFixed(1)},${(95 - ((Number(v) || 0) / max) * 85).toFixed(1)}`).join(" ");
  return `<svg class="spark" viewBox="0 0 100 100" preserveAspectRatio="none"><polyline points="${pts}" /></svg>`;
}

export function toast(message, ms = 2600, isAlert = false) {
  const el = $("toast");
  el.textContent = message;
  el.classList.toggle("is-alert", !!isAlert);
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), ms);
}

export function setSeg(container, attr, value) {
  container.querySelectorAll("button").forEach((b) => b.classList.toggle("is-on", b.dataset[attr] === value));
}

export const VEHICLE_CLASSES = new Set(["car", "truck", "bus", "motorcycle", "bicycle", "vehicle", "van"]);
export function classGroup(name) {
  if (name === "person") return "person";
  return VEHICLE_CLASSES.has(name) ? "vehicle" : "other";
}
