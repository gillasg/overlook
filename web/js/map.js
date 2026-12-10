// Map layer: native dark vector basemap on a globe, honest camera status dots,
// FOV cones, tracks, cross-camera trails. No fog, no sky haze, no repaint flash.
import { clusterFit } from "./cluster_fit.js";

export const STATUS_COLOR = {
  live: "#3ddc97",
  degraded: "#f2b544",
  archive: "#8792a8",
  offline: "#4b5260",
  pending: "#7aa2ff",
};
const SOURCE_COLOR = { live: STATUS_COLOR.live, archive: "#c9a46a" };
const TARGET_COLOR = "#e8edf5";

const DARK_STYLE_URL = "https://tiles.openfreemap.org/styles/dark";
const BG = "#0b0d12";

const emptyFC = () => ({ type: "FeatureCollection", features: [] });
const statusExpr = (prop = "status") => [
  "match", ["get", prop],
  "live", STATUS_COLOR.live,
  "degraded", STATUS_COLOR.degraded,
  "archive", STATUS_COLOR.archive,
  "pending", STATUS_COLOR.pending,
  STATUS_COLOR.offline,
];

// Last-resort basemap: raster dark tiles, so the map is never a blank grey sheet.
function fallbackStyle() {
  return {
    version: 8,
    projection: { type: "globe" },
    glyphs: "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf",
    sources: {
      carto: {
        type: "raster",
        tiles: ["a", "b", "c", "d"].map((s) => `https://${s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}@2x.png`),
        tileSize: 256,
        attribution: "© OpenStreetMap contributors © CARTO",
      },
    },
    layers: [
      { id: "background", type: "background", paint: { "background-color": BG } },
      { id: "carto", type: "raster", source: "carto", paint: { "raster-fade-duration": 0 } },
    ],
  };
}

async function loadBaseStyle() {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 2500);
  try {
    const res = await fetch(DARK_STYLE_URL, { signal: ctrl.signal });
    if (!res.ok) throw new Error(String(res.status));
    const style = await res.json();
    style.projection = { type: "globe" };
    delete style.sky;
    delete style.fog;
    for (const layer of style.layers) {
      if (layer.id === "background") layer.paint = { "background-color": BG };
      if (layer.id === "building") {
        layer.paint = { "fill-color": "#0d1219", "fill-outline-color": "rgba(120,150,180,0.20)", "fill-antialias": true };
      }
      if (layer.type === "raster") layer.paint = { ...(layer.paint || {}), "raster-fade-duration": 0 };
      // Keep only place and road names; drop POI/oneway clutter.
      if (layer.type === "symbol" && !/^place_|highway_name/.test(layer.id)) {
        layer.layout = { ...(layer.layout || {}), visibility: "none" };
      }
    }
    return { style, kind: "vector" };
  } catch (err) {
    return { style: fallbackStyle(), kind: "raster-fallback" };
  } finally {
    clearTimeout(timer);
  }
}

export class RadarMap {
  constructor(container, callbacks = {}) {
    this.container = container;
    this.el = typeof container === "string" ? document.getElementById(container) : container;
    this.callbacks = callbacks;
    this.ready = false;
    this.cameras = [];
    this.byo = [];
    this.activity = new Map();
    this.targets = new Map();
    this.current = new Map();
    this.trackMeta = new Map();
    this.showOffline = false;
    this.lastFrame = 0;
    this.basemap = "loading";
    this._setMapLoading(true);
    this.init();
  }

  // Tile-loading cue: at city zoom the fresh tiles take seconds to arrive and
  // the canvas would otherwise sit on the plain dark background looking
  // broken. Show a small pill until MapLibre goes idle (with a timed
  // fallback so a stuck tile load never leaves it up forever).
  _setMapLoading(on) {
    clearTimeout(this._loadingTimer);
    this.el?.classList.toggle("is-loading", !!on);
    if (on) {
      this._loadingTimer = setTimeout(() => this._setMapLoading(false), 6000);
    }
  }

  async init() {
    const { style, kind } = await loadBaseStyle();
    this.basemap = kind;
    this.map = new maplibregl.Map({
      container: this.container,
      style,
      center: [-20, 28],
      zoom: 1.5,
      pitch: 0,
      bearing: 0,
      attributionControl: false,
      antialias: true,
      maxPitch: 70,
      fadeDuration: 0,
      renderWorldCopies: false,
    });
    this.map.addControl(new maplibregl.AttributionControl({ compact: true }), "bottom-right");
    this.map.on("idle", () => this._setMapLoading(false));
    window.__overlookMap = this.map;
    this.map.on("load", () => {
      this.addLayers();
      this.ready = true;
      this.callbacks.onReady?.(kind);
      this.animate = this.animate.bind(this);
      requestAnimationFrame(this.animate);
    });
    this.map.on("error", (e) => console.warn("map error", e?.error?.message || e));
    window.addEventListener("resize", () => this.map.resize());
  }

  addLayers() {
    const map = this.map;
    const firstSymbol = (map.getStyle().layers || []).find((l) => l.type === "symbol")?.id;
    for (const id of ["clusters", "fovs", "cameras", "byo", "tracks", "links", "trajectories", "search", "trace", "trace-nodes"]) {
      map.addSource(`ov-${id}`, { type: "geojson", data: emptyFC() });
    }
    const add = (layer, before = firstSymbol) => map.addLayer(layer, before);

    // 3D buildings (restored from the pre-4b02acf look): height-ramped slate
    // extrusions, crisp from z14, only when the vector basemap is present.
    if (map.getSource("openmaptiles")) {
      add({
        id: "ov-buildings",
        type: "fill-extrusion",
        source: "openmaptiles",
        "source-layer": "building",
        minzoom: 14,
        filter: ["!", ["has", "hide_3d"]],
        paint: {
          "fill-extrusion-color": [
            "interpolate", ["linear"], ["coalesce", ["get", "render_height"], 8],
            0, "#18202e", 40, "#22344a", 120, "#2c465f", 300, "#38597a",
          ],
          "fill-extrusion-height": ["coalesce", ["get", "render_height"], 8],
          "fill-extrusion-base": ["coalesce", ["get", "render_min_height"], 0],
          "fill-extrusion-opacity": ["interpolate", ["linear"], ["zoom"], 14, 0.35, 15, 0.92],
          "fill-extrusion-vertical-gradient": true,
        },
      });
    }

    add({
      id: "ov-fov-fill", type: "fill", source: "ov-fovs", minzoom: 12,
      paint: { "fill-color": statusExpr(), "fill-opacity": ["+", 0.06, ["*", ["get", "activity"], 0.16]] },
    });
    add({
      id: "ov-fov-line", type: "line", source: "ov-fovs", minzoom: 12,
      paint: { "line-color": statusExpr(), "line-width": 1, "line-opacity": 0.45 },
    });

    for (const source of ["archive", "live"]) {
      add({
        id: `ov-traj-${source}`, type: "line", source: "ov-trajectories",
        filter: ["==", ["get", "source"], source],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: {
          "line-color": SOURCE_COLOR[source], "line-width": 1.6, "line-opacity": 0.55,
          ...(source === "archive" ? { "line-dasharray": [2, 2] } : {}),
        },
      });
      add({
        id: `ov-links-${source}`, type: "line", source: "ov-links",
        filter: ["==", ["get", "source"], source],
        layout: { "line-cap": "round" },
        paint: {
          "line-color": SOURCE_COLOR[source], "line-width": 1.2, "line-opacity": 0.5,
          ...(source === "archive" ? { "line-dasharray": [1, 2] } : {}),
        },
      });
    }

    add({
      id: "ov-tracks", type: "circle", source: "ov-tracks", minzoom: 13,
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 13, 2.2, 18, 5],
        "circle-color": ["match", ["get", "source"], "live", SOURCE_COLOR.live, SOURCE_COLOR.archive],
        "circle-opacity": ["case", ["get", "active"], 0.95, 0.15],
        "circle-stroke-color": BG, "circle-stroke-width": 1,
      },
    });

    add({
      id: "ov-search", type: "circle", source: "ov-search",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 12, 5, 18, 10],
        "circle-color": "rgba(0,0,0,0)", "circle-stroke-color": TARGET_COLOR, "circle-stroke-width": 1.6,
      },
    });

    add({
      id: "ov-trace", type: "line", source: "ov-trace",
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": TARGET_COLOR, "line-width": 2.6, "line-opacity": 0.95 },
    });
    add({
      id: "ov-trace-nodes", type: "circle", source: "ov-trace-nodes",
      paint: {
        "circle-radius": 5, "circle-color": BG,
        "circle-stroke-color": TARGET_COLOR, "circle-stroke-width": 2,
      },
    });

    // Cameras: status dot with a dark ring; selected camera gets a white ring.
    // Visible from the fit zoom of even country-scale clusters (so a fitted
    // freeway cluster shows its cameras, not just a beacon).
    add({
      id: "ov-camera", type: "circle", source: "ov-cameras", minzoom: 4.5,
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, 3, 14, 5, 18, 8],
        "circle-color": statusExpr(),
        "circle-stroke-color": ["case", ["get", "selected"], "#ffffff", BG],
        "circle-stroke-width": ["case", ["get", "selected"], 2.5, 1.5],
      },
    });
    add({
      id: "ov-byo", type: "circle", source: "ov-byo", minzoom: 9,
      paint: {
        "circle-radius": 5, "circle-color": BG,
        "circle-stroke-color": STATUS_COLOR.pending, "circle-stroke-width": 2,
      },
    });
    add({
      id: "ov-camera-label", type: "symbol", source: "ov-cameras", minzoom: 15.2,
      layout: {
        "text-field": ["get", "short"], "text-size": 11,
        "text-font": ["Noto Sans Regular"], "text-offset": [0, 1.1], "text-anchor": "top",
        "text-optional": true,
      },
      paint: { "text-color": "#aab3c2", "text-halo-color": BG, "text-halo-width": 1.4 },
    }, undefined);

    // Level-1 cluster beacons (hidden once zoomed into a city).
    add({
      id: "ov-cluster", type: "circle", source: "ov-clusters", maxzoom: 9,
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 1, 6, 8, 11],
        "circle-color": statusExpr("best"),
        "circle-stroke-color": BG, "circle-stroke-width": 2,
      },
    }, undefined);
    add({
      id: "ov-cluster-label", type: "symbol", source: "ov-clusters", maxzoom: 9,
      layout: {
        "text-field": ["get", "label"], "text-size": 12, "text-font": ["Noto Sans Regular"],
        "text-offset": [0, 1.2], "text-anchor": "top", "text-allow-overlap": false,
      },
      paint: { "text-color": "#dfe5ee", "text-halo-color": BG, "text-halo-width": 1.6 },
    }, undefined);

    const click = (layer, fn) => {
      map.on("click", layer, (e) => { const f = e.features?.[0]; if (f) fn(f.properties); });
      map.on("mouseenter", layer, () => { map.getCanvas().style.cursor = "pointer"; });
      map.on("mouseleave", layer, () => { map.getCanvas().style.cursor = ""; });
    };
    click("ov-cluster", (p) => this.callbacks.onClusterClick?.(p.id));
    click("ov-cluster-label", (p) => this.callbacks.onClusterClick?.(p.id));
    click("ov-camera", (p) => this.callbacks.onCameraClick?.(p.id));
    click("ov-camera-label", (p) => this.callbacks.onCameraClick?.(p.id));
    click("ov-tracks", (p) => this.callbacks.onTrackClick?.(p.id));
    click("ov-byo", (p) => this.callbacks.onByoClick?.(p.id));
    for (const s of ["archive", "live"]) click(`ov-traj-${s}`, (p) => this.callbacks.onTrajectoryClick?.(p.id));
  }

  set(id, features) {
    this.map?.getSource(`ov-${id}`)?.setData({ type: "FeatureCollection", features });
  }

  setClusters(clusters) {
    if (!this.ready) return;
    const order = ["live", "degraded", "archive", "offline"];
    this.set("clusters", (clusters || []).filter((c) => c.center && (c.center.lat || c.center.lon)).map((c) => {
      const counts = c.status_counts || {};
      const best = order.find((k) => (counts[k] || 0) > 0) || "offline";
      const live = counts.live || 0;
      return {
        type: "Feature",
        geometry: { type: "Point", coordinates: [c.center.lon, c.center.lat] },
        properties: {
          id: c.id, best,
          label: `${String(c.name || c.id).split(" / ")[0]} · ${live ? `${live} live` : `${c.camera_count} cams`}`,
        },
      };
    }));
  }

  setCameras(cameras, selectedId = null) {
    this.cameras = cameras || [];
    this.selectedId = selectedId;
    this.refreshCameras();
  }

  setActivity(counts) {
    this.activity = counts;
    this.refreshCameras();
  }

  setShowOffline(show) {
    this.showOffline = !!show;
    this.refreshCameras();
  }

  refreshCameras() {
    if (!this.ready) return;
    // Skip the GeoJSON rebuild when nothing visible changed (matters in
    // 1000-camera catalogue cities polled every second).
    const sig = [
      this.cameras.length, this.selectedId || "", this.showOffline ? 1 : 0,
      this.cameras.map((c) => `${c.id}:${c.status || ""}`).join(","),
      [...this.activity.entries()].map(([k, v]) => `${k}=${v}`).join(","),
    ].join("|");
    if (sig === this._camSig) return;
    this._camSig = sig;
    const points = [];
    const fovs = [];
    for (const cam of this.cameras) {
      const status = cam.status || "archive";
      if (status === "offline" && !this.showOffline) continue;
      if (cam.has_coordinates === false) continue;
      if (!Number.isFinite(cam.lat) || !Number.isFinite(cam.lon)) continue;
      const activity = Math.min(1, (this.activity.get?.(cam.id) || 0) / 5);
      points.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [cam.lon, cam.lat] },
        properties: { id: cam.id, status, short: shortName(cam.name), selected: cam.id === this.selectedId },
      });
      if (cam.fov_polygon?.length) {
        fovs.push({
          type: "Feature",
          geometry: { type: "Polygon", coordinates: [cam.fov_polygon] },
          properties: { id: cam.id, status, activity },
        });
      }
    }
    this.set("cameras", points);
    this.set("fovs", fovs);
  }

  setByo(items) {
    if (!this.ready) return;
    this.set("byo", (items || []).map((c) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [c.lon, c.lat] },
      properties: { id: c.id },
    })));
  }

  updateTracks(tracks, { showArchive = true } = {}) {
    if (!this.ready) return;
    const next = new Set();
    for (const tr of tracks || []) {
      if (!showArchive && tr.source !== "live") continue;
      next.add(tr.id);
      this.trackMeta.set(tr.id, tr);
      if (!this.current.has(tr.id)) this.current.set(tr.id, { lat: tr.lat, lon: tr.lon });
      this.targets.set(tr.id, { lat: tr.lat, lon: tr.lon });
    }
    for (const id of [...this.current.keys()]) {
      if (!next.has(id)) { this.current.delete(id); this.targets.delete(id); this.trackMeta.delete(id); }
    }
    this.refreshTracks();
  }

  refreshTracks() {
    const features = [];
    for (const [id, pos] of this.current) {
      const meta = this.trackMeta.get(id);
      if (!meta) continue;
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [pos.lon, pos.lat] },
        properties: { id, source: meta.source === "live" ? "live" : "archive", active: !!meta.active },
      });
    }
    this.set("tracks", features);
  }

  animate(ts) {
    requestAnimationFrame(this.animate);
    if (ts - this.lastFrame < 33 || !this.current.size) return;
    this.lastFrame = ts;
    let changed = false;
    for (const [id, target] of this.targets) {
      const cur = this.current.get(id);
      if (!cur) continue;
      const dLat = target.lat - cur.lat;
      const dLon = target.lon - cur.lon;
      if (Math.abs(dLat) > 1e-8 || Math.abs(dLon) > 1e-8) {
        cur.lat += dLat * 0.2;
        cur.lon += dLon * 0.2;
        changed = true;
      }
    }
    if (changed) this.refreshTracks();
  }

  drawLinks(links) {
    if (!this.ready) return;
    this.set("links", (links || []).filter((l) => (l.coordinates || []).length >= 2).map((l) => ({
      type: "Feature",
      geometry: { type: "LineString", coordinates: l.coordinates },
      properties: { id: l.id, source: l.source === "live" ? "live" : "archive" },
    })));
  }

  drawTrajectories(list) {
    if (!this.ready) return;
    this.set("trajectories", (list || []).filter((t) => (t.coordinates || []).length >= 2).map((t) => ({
      type: "Feature",
      geometry: { type: "LineString", coordinates: t.coordinates },
      properties: { id: t.entity_id || t.trajectory_id, source: t.source === "live" ? "live" : "archive" },
    })));
  }

  highlightSearch(points) {
    if (!this.ready) return;
    this.set("search", (points || [])
      .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon))
      .map((p) => ({ type: "Feature", geometry: { type: "Point", coordinates: [p.lon, p.lat] }, properties: {} })));
  }

  drawTrace(points, { fit = true } = {}) {
    if (!this.ready) return;
    const coords = (points || [])
      .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon))
      .map((p) => [p.lon, p.lat]);
    this.set("trace", coords.length >= 2 ? [{ type: "Feature", geometry: { type: "LineString", coordinates: coords }, properties: {} }] : []);
    this.set("trace-nodes", coords.map((c) => ({ type: "Feature", geometry: { type: "Point", coordinates: c }, properties: {} })));
    if (fit && coords.length >= 2) {
      const bounds = coords.reduce((b, c) => b.extend(c), new maplibregl.LngLatBounds(coords[0], coords[0]));
      this.map.fitBounds(bounds, { padding: this.padding(80), duration: 900, maxZoom: 17.5 });
    } else if (fit && coords.length === 1) {
      this.flyTo(coords[0][1], coords[0][0], 17.4);
    }
  }

  clearTrace() {
    this.set("trace", []);
    this.set("trace-nodes", []);
  }

  toggleLayer(name, visible) {
    if (!this.ready) return;
    const ids = {
      fov: ["ov-fov-fill", "ov-fov-line"],
      traj: ["ov-traj-archive", "ov-traj-live", "ov-links-archive", "ov-links-live"],
      tracks: ["ov-tracks"],
      buildings: ["ov-buildings"],
    }[name] || [];
    for (const id of ids) {
      if (this.map.getLayer(id)) this.map.setLayoutProperty(id, "visibility", visible ? "visible" : "none");
    }
  }

  padding(extra = 0) {
    const wide = window.innerWidth > 900;
    return wide
      ? { top: 84 + extra, bottom: 48 + extra, left: 40 + extra, right: (this.rightPanel ? 440 : 40) + extra }
      : { top: 100, bottom: window.innerHeight * 0.45, left: 20, right: 20 };
  }

  flyWorld() {
    this._setMapLoading(true);
    this._fitSig = null;
    this.map?.flyTo({ center: [-20, 28], zoom: 1.5, pitch: 0, bearing: 0, duration: 1400, essential: true, padding: this.padding() });
  }

  flyCluster(meta) {
    if (!meta?.center || !this.map) return;
    this._setMapLoading(true);
    this._fitSig = null;
    // Interim region view only: the full camera set arrives a moment later and
    // fitCluster() then frames every camera in the cluster. Never land on a
    // fixed street-level zoom, which looked like a single-camera snap.
    this.map.flyTo({
      center: [meta.center.lon, meta.center.lat],
      zoom: 11.8,
      pitch: 0,
      bearing: 0,
      duration: 1200,
      curve: 1.4,
      essential: true,
      padding: this.padding(),
    });
  }

  // Frame the whole cluster from its full camera set. Multi-camera clusters fit
  // their bounding box with padding; a one-camera cluster stops at city level
  // instead of max zooming onto the dot.
  fitCluster(cameras, meta = null) {
    if (!this.ready || !this.map) return false;
    const rect = this.el?.getBoundingClientRect?.();
    const fit = clusterFit(cameras, {
      width: rect?.width || window.innerWidth,
      height: rect?.height || window.innerHeight,
      padding: 72,
    });
    if (!fit) {
      if (meta) this.flyCluster(meta);
      return false;
    }
    const sig = [fit.kind, fit.count, fit.minLon, fit.minLat, fit.maxLon, fit.maxLat, fit.zoom].join("|");
    this.lastClusterFit = fit;
    this._setMapLoading(true);
    if (fit.kind === "single") {
      this._fitSig = sig;
      this.map.flyTo({
        center: [fit.center.lon, fit.center.lat],
        zoom: fit.zoom,
        pitch: 0,
        bearing: 0,
        duration: 1200,
        essential: true,
        padding: this.padding(),
      });
      return true;
    }
    if (sig === this._fitSig) return false;
    this._fitSig = sig;
    this.map.fitBounds(
      [[fit.minLon, fit.minLat], [fit.maxLon, fit.maxLat]],
      { padding: this.padding(32), maxZoom: 16, duration: 1300, essential: true },
    );
    return true;
  }

  flyTo(lat, lon, zoom = 17.2) {
    this._setMapLoading(true);
    this._fitSig = null;
    this.map?.flyTo({ center: [lon, lat], zoom, pitch: 50, duration: 1000, essential: true, padding: this.padding() });
  }
}

export function shortName(name) {
  return String(name || "").replace(/^NYC DOT\s+/i, "").replace(/\(.*?\)/g, "").replace(/\s+/g, " ").trim().slice(0, 24);
}
