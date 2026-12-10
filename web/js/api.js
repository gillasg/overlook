const BASE = "";

async function requestJSON(path, options = {}) {
  const headers = { Accept: "application/json", ...(options.headers || {}) };
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const res = await fetch(`${BASE}${path}`, { ...options, headers });
  if (!res.ok) {
    let detail = "";
    try { detail = JSON.stringify(await res.json()); } catch { detail = await res.text(); }
    throw new Error(`${res.status} ${res.statusText} ${detail}`.slice(0, 300));
  }
  return res.json();
}

const getJSON = (path) => requestJSON(path);

export const api = {
  health: () => getJSON("/api/health"),
  clusters: () => getJSON("/api/clusters"),
  cluster: (id, { limit = null, offset = 0 } = {}) => {
    const params = new URLSearchParams();
    if (limit != null) params.set("limit", String(limit));
    if (offset) params.set("offset", String(offset));
    const qs = params.toString();
    return getJSON(`/api/clusters/${encodeURIComponent(id)}${qs ? `?${qs}` : ""}`);
  },
  cameras: (cluster) => getJSON(`/api/cameras${cluster ? `?cluster=${encodeURIComponent(cluster)}` : ""}`),
  camerasPage: ({ cluster = null, q = null, limit = null, offset = 0, bbox = null } = {}) => {
    const params = new URLSearchParams();
    if (cluster) params.set("cluster", cluster);
    if (q) params.set("q", q);
    if (limit != null) params.set("limit", String(limit));
    if (offset) params.set("offset", String(offset));
    if (bbox) params.set("bbox", bbox);
    return getJSON(`/api/cameras?${params.toString()}`);
  },
  camerasSearch: (q, limit = 8) =>
    getJSON(`/api/cameras?q=${encodeURIComponent(q)}&limit=${limit}`),
  tracks: (cluster) => getJSON(`/api/tracks?cluster=${encodeURIComponent(cluster)}`),
  track: (id) => getJSON(`/api/tracks/${encodeURIComponent(id)}`),
  entity: (id) => getJSON(`/api/entities/${encodeURIComponent(id)}`),
  entities: (cluster) => getJSON(`/api/entities${cluster ? `?cluster=${encodeURIComponent(cluster)}` : ""}`),
  search: (q, cluster, k = 12, mode = "all", window = "all", sort = "relevance") =>
    getJSON(
      `/api/search?q=${encodeURIComponent(q)}&cluster=${encodeURIComponent(cluster)}&k=${k}` +
      `&mode=${encodeURIComponent(mode)}&window=${encodeURIComponent(window)}&sort=${encodeURIComponent(sort)}`,
    ),
  stats: () => getJSON("/api/stats"),
  crowd: (cluster) => getJSON(`/api/crowd?cluster=${encodeURIComponent(cluster || "all")}`),
  links: (cluster) => getJSON(`/api/links?cluster=${encodeURIComponent(cluster || "all")}`),
  trajectories: (cluster, source = "all") =>
    getJSON(`/api/trajectories?cluster=${encodeURIComponent(cluster || "all")}&source=${encodeURIComponent(source)}`),
  anomalies: (cluster) => getJSON(`/api/anomalies?cluster=${encodeURIComponent(cluster || "all")}`),
  triage: (payload) => requestJSON("/api/triage", { method: "POST", body: JSON.stringify(payload) }),
  cameraTelemetry: (id) => getJSON(`/api/cameras/${encodeURIComponent(id)}/telemetry`),
  frameUrl: (id, index = null) => {
    const suffix = index == null ? "" : `?index=${index}`;
    return `/api/cameras/${encodeURIComponent(id)}/frame${suffix}`;
  },
  overview: () => getJSON("/api/overview"),
  timeline: (id) => getJSON(`/api/cameras/${encodeURIComponent(id)}/timeline`),
  byo: () => getJSON("/api/byo"),
  byoAdd: (cam) => requestJSON("/api/byo", { method: "POST", body: JSON.stringify(cam) }),
  byoDelete: (id) => requestJSON(`/api/byo/${encodeURIComponent(id)}`, { method: "DELETE" }),
  alerts: () => getJSON("/api/alerts"),
  alertCreate: (rule) => requestJSON("/api/alerts", { method: "POST", body: JSON.stringify(rule) }),
  alertUpdate: (id, patch) =>
    requestJSON(`/api/alerts/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(patch) }),
  alertDelete: (id) => requestJSON(`/api/alerts/${encodeURIComponent(id)}`, { method: "DELETE" }),
  alertTest: (id) => requestJSON(`/api/alerts/${encodeURIComponent(id)}/test`, { method: "POST" }),
  alertEvaluate: () => requestJSON("/api/alerts/evaluate", { method: "POST" }),
};
