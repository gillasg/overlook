const STYLE_URL = "https://tiles.openfreemap.org/styles/liberty";

const CAMERA_FILL = ["match", ["get", "tier"], "spatial_radar", "#ffc46b", "#6fe6ff"];
const SOURCE_FILL = ["match", ["get", "source"], "live", "#6fe6ff", "#ffc46b"];

const emptyFC = () => ({ type: "FeatureCollection", features: [] });

export class RadarMap {
  constructor(container, callbacks = {}) {
    this.callbacks = callbacks;
    this.targets = new Map();
    this.current = new Map();
    this.trackMeta = new Map();
    this.cameraList = [];
    this.activity = new Map();
    this.lastFrame = 0;
    this.lastPulse = 0;
    this.ready = false;
    this.buildingsVisible = true;
    this.buildingOpacity = 0.82;
    this._buildingRaf = null;

    this.map = new maplibregl.Map({
      container,
      style: STYLE_URL,
      center: [139.7009, 35.694],
      zoom: 16,
      pitch: 55,
      bearing: 24,
      antialias: true,
      attributionControl: false,
      maxPitch: 75,
    });
    this.map.addControl(new maplibregl.AttributionControl({ compact: true }), "bottom-right");
    window.__overlookMap = this.map;

    this.map.on("load", () => {
      this.applyDarkStyle();
      this.addSourcesAndLayers();
      this.ready = true;
      this.callbacks.onReady?.();
      this.animate = this.animate.bind(this);
      requestAnimationFrame(this.animate);
    });

    window.addEventListener("resize", () => this.map.resize());
  }

  setSky() {
    try {
      this.map.setSky({
        "sky-color": "#05070c",
        "horizon-color": "#0a1a2a",
        "fog-color": "#05070c",
        "fog-ground-blend": 0.45,
        "horizon-fog-blend": 0.5,
        "sky-horizon-blend": 0.7,
        "atmosphere-blend": 0.85,
      });
    } catch (err) { /* older maplibre */ }
    try {
      this.map.setFog({ color: "#05070c", "high-color": "#0a1a2a", "horizon-blend": 0.4, "space-color": "#020408", "star-intensity": 0.1 });
    } catch (err) { /* noop */ }
  }

  applyDarkStyle() {
    const map = this.map;
    this.setSky();
    const paint = (layer, prop, value) => {
      if (map.getLayer(layer)) {
        try { map.setPaintProperty(layer, prop, value); } catch (err) { /* noop */ }
      }
    };
    paint("background", "background-color", "#04070d");
    paint("water", "fill-color", "#050c16");
    paint("waterway", "line-color", "#071421");
    paint("landcover_grass", "fill-color", "#071017");
    paint("landuse", "fill-color", "#071018");
    paint("building", "fill-color", "#0a131e");
    paint("building", "fill-outline-color", "rgba(90,160,200,0.10)");
    paint("building-3d", "fill-extrusion-color", [
      "interpolate", ["linear"], ["get", "render_height"],
      0, "#0a1522", 40, "#0d1d2e", 120, "#10283e", 300, "#13344e",
    ]);
    paint("building-3d", "fill-extrusion-opacity", 0.82);
    paint("boundary_state", "line-color", "rgba(90,160,200,0.12)");
    paint("boundary_country", "line-color", "rgba(90,160,200,0.18)");
    paint("road_area_pattern", "fill-color", "#070d14");

    for (const layer of map.getStyle().layers || []) {
      if (layer.type === "symbol") {
        if (layer.id !== "overlook-camera-label") {
          try { map.setLayoutProperty(layer.id, "visibility", "none"); } catch (err) { /* noop */ }
        }
        continue;
      }
      const id = layer.id || "";
      if (layer.type === "line" && /^(road|bridge|tunnel)_/.test(id)) {
        const casing = id.endsWith("_casing") || id.includes("_casing");
        const major = /motorway|trunk_primary|secondary_tertiary/.test(id) && !casing;
        const color = casing ? "#08111a" : major ? "#152a3d" : "#0e1a26";
        try { map.setPaintProperty(id, "line-color", color); } catch (err) { /* noop */ }
        try { map.setPaintProperty(id, "line-opacity", 0.92); } catch (err) { /* noop */ }
      } else if (layer.type === "fill" && /water|landcover|landuse|road_area/.test(id)) {
        try { map.setPaintProperty(id, "fill-color", id.includes("water") ? "#050c15" : "#060d14"); } catch (err) { /* noop */ }
      }
    }
  }

  addSourcesAndLayers() {
    const map = this.map;
    const firstSymbol = (map.getStyle().layers || []).find((l) => l.type === "symbol")?.id;

    map.addSource("overlook-fovs", { type: "geojson", data: emptyFC() });
    map.addSource("overlook-cameras", { type: "geojson", data: emptyFC() });
    map.addSource("overlook-tracks", { type: "geojson", data: emptyFC() });
    map.addSource("overlook-heat", { type: "geojson", data: emptyFC() });
    map.addSource("overlook-links", { type: "geojson", data: emptyFC() });
    map.addSource("overlook-trajectories", { type: "geojson", data: emptyFC() });
    map.addSource("overlook-search", { type: "geojson", data: emptyFC() });
    map.addSource("overlook-trace", { type: "geojson", data: emptyFC() });

    const add = (layer) => map.addLayer(layer, firstSymbol);

    add({
      id: "overlook-fov-fill",
      type: "fill",
      source: "overlook-fovs",
      paint: {
        "fill-color": CAMERA_FILL,
        "fill-opacity": ["+", 0.09, ["*", ["coalesce", ["get", "activity"], 0], 0.18]],
      },
    });
    add({
      id: "overlook-fov-line",
      type: "line",
      source: "overlook-fovs",
      paint: {
        "line-color": CAMERA_FILL,
        "line-width": 1.4,
        "line-opacity": 0.7,
        "line-dasharray": [3, 3],
      },
    });

    add({
      id: "overlook-heat",
      type: "heatmap",
      source: "overlook-heat",
      layout: { visibility: "none" },
      paint: {
        "heatmap-weight": ["coalesce", ["get", "weight"], 1],
        "heatmap-intensity": ["interpolate", ["linear"], ["zoom"], 12, 0.55, 18, 1.5],
        "heatmap-radius": ["interpolate", ["linear"], ["zoom"], 12, 12, 18, 36],
        "heatmap-opacity": 0.72,
        "heatmap-color": [
          "interpolate", ["linear"], ["heatmap-density"],
          0, "rgba(4,7,13,0)",
          0.15, "rgba(40,120,180,0.35)",
          0.4, "rgba(80,220,255,0.55)",
          0.7, "rgba(180,120,255,0.65)",
          1, "rgba(255,120,160,0.82)",
        ],
      },
    });

    add({
      id: "overlook-camera-halo",
      type: "circle",
      source: "overlook-cameras",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 12, 7, 18, 20],
        "circle-color": CAMERA_FILL,
        "circle-blur": 1,
        "circle-opacity": 0.32,
      },
    });
    add({
      id: "overlook-camera-dot",
      type: "circle",
      source: "overlook-cameras",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 12, 3.5, 18, 7],
        "circle-color": CAMERA_FILL,
        "circle-stroke-color": "#04070d",
        "circle-stroke-width": 1.5,
        "circle-opacity": ["case", ["get", "online"], 0.95, 0.35],
      },
    });
    add({
      id: "overlook-camera-label",
      type: "symbol",
      source: "overlook-cameras",
      layout: {
        "text-field": ["get", "short"],
        "text-size": 10,
        "text-font": ["Noto Sans Regular"],
        "text-offset": [0, 1.15],
        "text-anchor": "top",
        "text-letter-spacing": 0.08,
        "text-allow-overlap": false,
      },
      paint: { "text-color": "#8fb6cc", "text-halo-color": "#04070d", "text-halo-width": 1.2 },
    });

    for (const source of ["archive", "live"]) {
      const color = source === "live" ? "#6fe6ff" : "#ffc46b";
      add({
        id: `overlook-links-${source}-glow`,
        type: "line",
        source: "overlook-links",
        filter: ["==", ["get", "source"], source],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": color, "line-width": source === "live" ? 9 : 6, "line-opacity": source === "live" ? 0.2 : 0.12, "line-blur": 6 },
      });
      add({
        id: `overlook-links-${source}`,
        type: "line",
        source: "overlook-links",
        filter: ["==", ["get", "source"], source],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: {
          "line-color": color,
          "line-width": source === "live" ? 2 : 1.3,
          "line-opacity": source === "live" ? 0.92 : 0.62,
          "line-dasharray": source === "live" ? [1, 0] : [2, 3],
        },
      });
    }

    for (const source of ["archive", "live"]) {
      const color = source === "live" ? "#6fe6ff" : "#ffc46b";
      add({
        id: `overlook-traj-${source}-glow`,
        type: "line",
        source: "overlook-trajectories",
        filter: ["==", ["get", "source"], source],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": color, "line-width": 10, "line-opacity": 0.16, "line-blur": 7 },
      });
      add({
        id: `overlook-traj-${source}`,
        type: "line",
        source: "overlook-trajectories",
        filter: ["==", ["get", "source"], source],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: {
          "line-color": color,
          "line-width": 2.1,
          "line-opacity": 0.88,
          "line-dasharray": source === "live" ? [1, 0] : [3, 2],
        },
      });
    }

    add({
      id: "overlook-search-halo",
      type: "circle",
      source: "overlook-search",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 12, 12, 18, 30],
        "circle-color": "#bff6ff",
        "circle-opacity": 0.16,
        "circle-blur": 1,
      },
    });
    add({
      id: "overlook-search-pin",
      type: "circle",
      source: "overlook-search",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 12, 4, 18, 8],
        "circle-color": "#eaffff",
        "circle-stroke-color": "#6fe6ff",
        "circle-stroke-width": 1.5,
        "circle-opacity": 0.95,
      },
    });

    add({
      id: "overlook-trace-glow",
      type: "line",
      source: "overlook-trace",
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#6fe6ff", "line-width": 9, "line-opacity": 0.12, "line-blur": 6 },
    });
    add({
      id: "overlook-trace-line",
      type: "line",
      source: "overlook-trace",
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#bff6ff", "line-width": 1.8, "line-opacity": 0.9, "line-dasharray": [1.5, 1.5] },
    });

    add({
      id: "overlook-tracks-glow",
      type: "circle",
      source: "overlook-tracks",
      paint: {
        "circle-radius": ["case", ["get", "active"], 11, 5],
        "circle-color": SOURCE_FILL,
        "circle-blur": 1,
        "circle-opacity": ["case", ["get", "active"], 0.3, 0.04],
      },
    });
    add({
      id: "overlook-tracks-dot",
      type: "circle",
      source: "overlook-tracks",
      paint: {
        "circle-radius": [
          "interpolate", ["linear"], ["zoom"],
          12, ["case", ["==", ["get", "class_name"], "person"], 2.6, 3.1],
          18, ["case", ["==", ["get", "class_name"], "person"], 5.2, 6.2],
        ],
        "circle-color": SOURCE_FILL,
        "circle-stroke-color": "#04070d",
        "circle-stroke-width": 1,
        "circle-opacity": ["case", ["get", "active"], 1, 0.14],
        "circle-stroke-opacity": ["case", ["get", "active"], 0.9, 0.1],
      },
    });

    map.on("click", "overlook-tracks-dot", (e) => {
      const f = e.features?.[0];
      if (f) this.callbacks.onTrackClick?.(f.properties.id);
    });
    for (const layer of ["overlook-traj-archive", "overlook-traj-live"]) {
      map.on("click", layer, (e) => {
        const f = e.features?.[0];
        if (f) this.callbacks.onTrajectoryClick?.(f.properties.id);
      });
    }
    for (const layer of ["overlook-camera-dot", "overlook-camera-halo", "overlook-camera-label"]) {
      map.on("click", layer, (e) => {
        const f = e.features?.[0];
        if (f) this.callbacks.onCameraClick?.(f.properties.id);
      });
    }
    for (const layer of ["overlook-tracks-dot", "overlook-camera-dot", "overlook-camera-label", "overlook-traj-archive", "overlook-traj-live"]) {
      map.on("mouseenter", layer, () => { map.getCanvas().style.cursor = "pointer"; });
      map.on("mouseleave", layer, () => { map.getCanvas().style.cursor = ""; });
    }
  }

  setCluster(meta) {
    if (!meta?.center) return;
    const layout = {
      times_square: { zoom: 15.9, bearing: -22 },
      shibuya: { zoom: 16.3, bearing: -8 },
      shinjuku: { zoom: 16.3, bearing: 24 },
      caltrans_d12_santa_ana: { zoom: 13.9, bearing: 8 },
      caltrans_d11_san_diego: { zoom: 14.1, bearing: -8 },
    }[meta.id] || { zoom: 16, bearing: 0 };
    this.map.flyTo({
      center: [meta.center.lon, meta.center.lat],
      zoom: layout.zoom,
      pitch: meta.id?.startsWith("caltrans") ? 45 : 55,
      bearing: layout.bearing,
      duration: 1400,
      essential: true,
      padding: { right: 390, bottom: 80 },
    });
  }

  shortName(name) {
    return (name || "")
      .replace(/^NYC DOT\s+/i, "")
      .replace(/\(.*?\)/g, "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 22);
  }

  updateCameras(cameras) {
    this.cameraList = cameras || [];
    this.refreshCameraSources();
  }

  updateActivity(counts) {
    this.activity = counts instanceof Map ? counts : new Map(Object.entries(counts || {}));
    this.refreshCameraSources();
  }

  refreshCameraSources() {
    if (!this.ready) return;
    const points = [];
    const fovs = [];
    for (const cam of this.cameraList) {
      const live = this.activity.get(cam.id) || 0;
      const activity = Math.min(1, live / 5);
      points.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [cam.lon, cam.lat] },
        properties: {
          id: cam.id,
          name: cam.name,
          short: this.shortName(cam.name),
          tier: cam.tier || "identity_hd",
          online: cam.online !== false,
          heading: cam.heading_deg,
          fov: cam.fov_deg,
          resolution: cam.resolution,
          operator: cam.operator,
          feed_state: cam.feed_state || "ARCHIVE",
          live: !!cam.live,
          activity,
        },
      });
      if (cam.fov_polygon?.length) {
        fovs.push({
          type: "Feature",
          geometry: { type: "Polygon", coordinates: [cam.fov_polygon] },
          properties: { id: cam.id, tier: cam.tier || "identity_hd", activity },
        });
      }
    }
    this.map.getSource("overlook-cameras")?.setData({ type: "FeatureCollection", features: points });
    this.map.getSource("overlook-fovs")?.setData({ type: "FeatureCollection", features: fovs });
  }

  updateTracks(tracks) {
    if (!this.ready) return;
    const nextIds = new Set();
    for (const tr of tracks) {
      nextIds.add(tr.id);
      this.trackMeta.set(tr.id, tr);
      const target = { lat: tr.lat, lon: tr.lon, active: tr.active, source: tr.source || "archive" };
      const cur = this.current.get(tr.id);
      if (!cur) this.current.set(tr.id, { lat: tr.lat, lon: tr.lon });
      this.targets.set(tr.id, target);
    }
    for (const id of this.current.keys()) {
      if (!nextIds.has(id)) {
        this.current.delete(id);
        this.targets.delete(id);
      }
    }
    this.refreshTrackSource();
  }

  refreshTrackSource() {
    const features = [];
    const heat = [];
    for (const [id, pos] of this.current) {
      const meta = this.trackMeta.get(id);
      if (!meta) continue;
      const target = this.targets.get(id) || {};
      const active = target.active ?? true;
      const source = meta.source || "archive";
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [pos.lon, pos.lat] },
        properties: {
          id,
          class_name: meta.class_name,
          active,
          entity_id: meta.entity_id,
          camera_id: meta.camera_id,
          source,
        },
      });
      if (active) {
        heat.push({
          type: "Feature",
          geometry: { type: "Point", coordinates: [pos.lon, pos.lat] },
          properties: { weight: source === "live" ? 1.8 : 1 },
        });
      }
    }
    this.map.getSource("overlook-tracks")?.setData({ type: "FeatureCollection", features });
    this.map.getSource("overlook-heat")?.setData({ type: "FeatureCollection", features: heat });
  }

  animate(ts) {
    requestAnimationFrame(this.animate);
    if (!this.ready) return;
    if (ts - this.lastPulse > 90) {
      this.lastPulse = ts;
      const pulse = 0.5 + 0.5 * Math.sin(ts / 620);
      try {
        this.map.setPaintProperty("overlook-fov-fill", "fill-opacity", [
          "+", 0.09, ["*", ["coalesce", ["get", "activity"], 0], 0.1 + 0.14 * pulse],
        ]);
      } catch (err) { /* noop */ }
    }
    if (ts - this.lastFrame < 28) return;
    this.lastFrame = ts;
    let changed = false;
    for (const [id, target] of this.targets) {
      const cur = this.current.get(id);
      if (!cur) continue;
      const dLat = target.lat - cur.lat;
      const dLon = target.lon - cur.lon;
      if (Math.abs(dLat) > 1e-9 || Math.abs(dLon) > 1e-9) {
        cur.lat += dLat * 0.16;
        cur.lon += dLon * 0.16;
        changed = true;
      }
    }
    if (changed) this.refreshTrackSource();
  }

  drawLinks(links) {
    if (!this.ready) return;
    const features = [];
    for (const link of links || []) {
      const coords = link.coordinates || [];
      if (coords.length < 2) continue;
      features.push({
        type: "Feature",
        geometry: { type: "LineString", coordinates: coords },
        properties: {
          id: link.id,
          source: link.source || "archive",
          entity_id: link.entity_id,
          score: link.score,
          distance_m: link.distance_m,
          travel_s: link.travel_s,
          cameras: (link.cameras || []).join(","),
        },
      });
    }
    this.map.getSource("overlook-links")?.setData({ type: "FeatureCollection", features });
  }

  drawTrajectories(trajectories) {
    if (!this.ready) return;
    const features = [];
    for (const trajectory of trajectories || []) {
      const coords = trajectory.coordinates || [];
      if (coords.length < 2) continue;
      features.push({
        type: "Feature",
        geometry: { type: "LineString", coordinates: coords },
        properties: {
          id: trajectory.entity_id || trajectory.trajectory_id,
          source: trajectory.source || "archive",
          label: trajectory.label || "ARCHIVE",
          class_name: trajectory.class_name,
          cameras: (trajectory.cameras || []).join(","),
          distance_m: trajectory.distance_m,
          travel_s: trajectory.travel_s,
          match: trajectory.match,
        },
      });
    }
    this.map.getSource("overlook-trajectories")?.setData({
      type: "FeatureCollection",
      features,
    });
  }

  highlightSearch(points) {
    if (!this.ready) return;
    const features = (points || [])
      .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon))
      .map((p) => ({
        type: "Feature",
        geometry: { type: "Point", coordinates: [p.lon, p.lat] },
        properties: {
          id: p.track_id,
          source: p.source || "archive",
          score: p.score,
        },
      }));
    this.map.getSource("overlook-search")?.setData({ type: "FeatureCollection", features });
  }

  drawHandoffs(entities, tracks) {
    // Backward-compatible helper: build archive links from entity track positions.
    if (!this.ready) return;
    const byId = new Map((tracks || []).map((t) => [t.id, t]));
    const links = [];
    for (const ent of entities || []) {
      const nodes = (ent.track_ids || [])
        .map((id) => byId.get(id))
        .filter(Boolean)
        .sort((a, b) => (a.started_at || 0) - (b.started_at || 0));
      if (nodes.length >= 2) {
        links.push({
          id: `archive:${ent.entity_id}`,
          source: "archive",
          entity_id: ent.entity_id,
          coordinates: nodes.map((t) => [t.lon, t.lat]),
          cameras: nodes.map((t) => t.camera_id),
        });
      }
    }
    this.drawLinks(links);
  }

  drawTrace(path, entityId = null) {
    if (!this.ready) return;
    const coords = [];
    for (const p of path || []) {
      if (Number.isFinite(p.lat) && Number.isFinite(p.lon)) coords.push([p.lon, p.lat]);
      if (Number.isFinite(p.last_lat) && Number.isFinite(p.last_lon)) coords.push([p.last_lon, p.last_lat]);
    }
    const features = coords.length >= 2 ? [{
      type: "Feature",
      geometry: { type: "LineString", coordinates: coords },
      properties: { entity_id: entityId },
    }] : [];
    this.map.getSource("overlook-trace")?.setData({ type: "FeatureCollection", features });
    if (coords.length >= 2) {
      const bounds = coords.reduce((b, c) => b.extend(c), new maplibregl.LngLatBounds(coords[0], coords[0]));
      this.map.fitBounds(bounds, {
        padding: { top: 140, bottom: 170, left: 320, right: 400 },
        duration: 900,
        maxZoom: 17.6,
      });
    }
  }

  clearTrace() {
    this.map.getSource("overlook-trace")?.setData(emptyFC());
  }

  toggleLayer(layer, visible) {
    if (!this.ready) return;
    const ids = {
      fov: ["overlook-fov-fill", "overlook-fov-line"],
      heat: ["overlook-heat"],
      handoff: ["overlook-links-archive-glow", "overlook-links-archive", "overlook-links-live-glow", "overlook-links-live"],
      traj: ["overlook-traj-archive-glow", "overlook-traj-archive", "overlook-traj-live-glow", "overlook-traj-live"],
      labels: ["overlook-camera-label"],
    }[layer] || [];
    for (const id of ids) {
      try { this.map.setLayoutProperty(id, "visibility", visible ? "visible" : "none"); } catch (err) { /* noop */ }
    }
  }

  toggleBuildings(visible) {
    this.buildingsVisible = !!visible;
    const map = this.map;
    if (!map.getLayer("building-3d") && !map.getLayer("building")) return;
    const target = visible ? 0.82 : 0.0;
    if (visible) {
      for (const id of ["building-3d", "building"]) {
        try { map.setLayoutProperty(id, "visibility", "visible"); } catch (err) { /* noop */ }
      }
    }
    if (this._buildingRaf) cancelAnimationFrame(this._buildingRaf);
    const from = Math.min(1, Math.max(0, Number(this.buildingOpacity) || 0));
    const started = performance.now();
    const duration = 340;
    const step = (now) => {
      const t = Math.min(1, Math.max(0, (now - started) / duration));
      const value = Math.min(1, Math.max(0, from + (target - from) * t));
      this.buildingOpacity = value;
      try { map.setPaintProperty("building-3d", "fill-extrusion-opacity", value); } catch (err) { /* noop */ }
      try { map.setPaintProperty("building", "fill-opacity", Math.min(1, 0.9 * (value / 0.82))); } catch (err) { /* noop */ }
      if (t < 1) {
        this._buildingRaf = requestAnimationFrame(step);
      } else {
        this._buildingRaf = null;
        if (!visible) {
          try { map.setLayoutProperty("building-3d", "visibility", "none"); } catch (err) { /* noop */ }
          try { map.setLayoutProperty("building", "visibility", "none"); } catch (err) { /* noop */ }
        }
      }
    };
    this._buildingRaf = requestAnimationFrame(step);
  }

  flyTo(lat, lon, zoom = 17.2) {
    this.map.flyTo({
      center: [lon, lat],
      zoom,
      pitch: 50,
      duration: 1100,
      essential: true,
      padding: { right: 390, bottom: 80 },
    });
  }

  cameraPopup(cameraById, id) {
    const cam = cameraById.get(id);
    if (!cam) return;
    const el = document.createElement("div");
    el.className = "sam-popup-inner";
    const badge = cam.feed_state || "ARCHIVE";
    el.innerHTML = `
      <div class="pop-name">${escapeHtml(cam.name)}</div>
      <div class="pop-row">${escapeHtml(cam.operator || "")}</div>
      <div class="pop-row">${escapeHtml(cam.resolution || "")} · ${escapeHtml(cam.tier || "")}</div>
      <div class="pop-row">${cam.online ? "ONLINE" : "OFFLINE"} · ${escapeHtml(badge)} · ${escapeHtml(cam.calibration?.status || "unknown")}</div>
      <button class="pop-open" type="button">OPEN LIVE FEED</button>
    `;
    el.querySelector(".pop-open")?.addEventListener("click", () => this.callbacks.onCameraFeed?.(id));
    new maplibregl.Popup({ closeButton: false, className: "sam-popup", offset: 12 })
      .setLngLat([cam.lon, cam.lat])
      .setDOMContent(el)
      .addTo(this.map);
  }
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
