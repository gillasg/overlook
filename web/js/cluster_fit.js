// Pure geometry for fitting a cluster's full camera set into the viewport.
//
// Cluster metadata only carries a centroid, so a fixed zoom snaps a sprawling
// freeway cluster onto whichever camera sits nearest the average. These helpers
// derive the bounding box from every mapped camera instead, and give the caller
// a zoom that provably keeps the whole box on screen.

export const TILE_SIZE = 512;
export const MAX_FIT_ZOOM = 16;
export const SINGLE_CAMERA_ZOOM = 14.2;

export function hasCoords(camera) {
  return Number.isFinite(camera?.lat) && Number.isFinite(camera?.lon);
}

export function clusterBounds(cameras) {
  let minLat = Infinity, minLon = Infinity, maxLat = -Infinity, maxLon = -Infinity;
  let count = 0;
  for (const camera of cameras || []) {
    if (!hasCoords(camera)) continue;
    const lat = Number(camera.lat);
    const lon = Number(camera.lon);
    minLat = Math.min(minLat, lat);
    minLon = Math.min(minLon, lon);
    maxLat = Math.max(maxLat, lat);
    maxLon = Math.max(maxLon, lon);
    count += 1;
  }
  if (!count) return null;
  return {
    minLon, minLat, maxLon, maxLat, count,
    center: { lat: (minLat + maxLat) / 2, lon: (minLon + maxLon) / 2 },
  };
}

// Web-Mercator normalised coordinates (0..1 across the world).
export function project(lat, lon) {
  const clamped = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const sin = Math.sin((clamped * Math.PI) / 180);
  return {
    x: (lon + 180) / 360,
    y: 0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI),
  };
}

// Largest fractional zoom at which the bounds still fit inside the padded
// viewport. Returned zoom is what "covers every camera" means numerically.
export function fitZoom(bounds, width, height, padding = 64, maxZoom = MAX_FIT_ZOOM) {
  if (!bounds || !(width > 0) || !(height > 0)) return null;
  const northWest = project(bounds.maxLat, bounds.minLon);
  const southEast = project(bounds.minLat, bounds.maxLon);
  const dx = Math.max(Math.abs(southEast.x - northWest.x), 1e-12);
  const dy = Math.max(Math.abs(southEast.y - northWest.y), 1e-12);
  const availableWidth = Math.max(1, width - padding * 2);
  const availableHeight = Math.max(1, height - padding * 2);
  const zoomX = Math.log2(availableWidth / (dx * TILE_SIZE));
  const zoomY = Math.log2(availableHeight / (dy * TILE_SIZE));
  return Math.max(0, Math.min(maxZoom, Math.min(zoomX, zoomY)));
}

export function clusterFit(cameras, {
  width = 1440,
  height = 900,
  padding = 64,
  maxZoom = MAX_FIT_ZOOM,
  singleZoom = SINGLE_CAMERA_ZOOM,
} = {}) {
  const bounds = clusterBounds(cameras);
  if (!bounds) return null;
  if (bounds.count === 1) {
    return { kind: "single", ...bounds, zoom: Math.min(singleZoom, maxZoom) };
  }
  return { kind: "fit", ...bounds, zoom: fitZoom(bounds, width, height, padding, maxZoom) };
}
