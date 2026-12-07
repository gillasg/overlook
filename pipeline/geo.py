"""Geodesy, camera pose maths and pixel <-> GPS homographies.

All camera geometry in Overlook is expressed as four pixel points paired with four
ground GPS points. The pair is solved into a 3x3 perspective transform, so any pixel in
the frame can be projected to ``(lon, lat)`` and back. Pose-derived homographies are an
honest approximation of a flat street plane: they are useful for the radar and for the
walking-speed gate, and they are explicitly marked ``verified: false`` until a human
clicks real landmarks with ``tools/calibrate_homography.py``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

import cv2
import numpy as np

EARTH_R = 6371008.8


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def destination(lat: float, lon: float, bearing_deg: float, dist_m: float) -> tuple[float, float]:
    """Point ``dist_m`` metres from ``(lat, lon)`` on ``bearing_deg`` (clockwise from north)."""
    br = math.radians(bearing_deg)
    p1 = math.radians(lat)
    l1 = math.radians(lon)
    dr = dist_m / EARTH_R
    p2 = math.asin(math.sin(p1) * math.cos(dr) + math.cos(p1) * math.sin(dr) * math.cos(br))
    l2 = l1 + math.atan2(
        math.sin(br) * math.sin(dr) * math.cos(p1),
        math.cos(dr) - math.sin(p1) * math.sin(p2),
    )
    return math.degrees(p2), ((math.degrees(l2) + 540) % 360) - 180


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def bearing_delta(a: float, b: float) -> float:
    """Signed smallest difference a-b in degrees, range [-180, 180)."""
    return ((a - b + 180) % 360) - 180


@dataclass(frozen=True)
class CameraPose:
    lat: float
    lon: float
    height_m: float
    heading_deg: float
    fov_deg: float
    pitch_deg: float = -10.0
    image_w: int = 1920
    image_h: int = 1080

    @property
    def focal_px(self) -> float:
        return (self.image_w / 2.0) / math.tan(math.radians(self.fov_deg) / 2.0)


def ground_to_pixel(
    pose: CameraPose, forward_m: float, lateral_m: float
) -> tuple[float, float]:
    """Project a flat-ground point (relative to the camera) into pixels."""
    pitch = math.radians(pose.pitch_deg)
    x_c = lateral_m
    y_c = forward_m * math.sin(pitch) + pose.height_m * math.cos(pitch)
    z_c = forward_m * math.cos(pitch) - pose.height_m * math.sin(pitch)
    z_c = max(z_c, 1e-3)
    f = pose.focal_px
    u = pose.image_w / 2.0 + f * x_c / z_c
    v = pose.image_h / 2.0 + f * y_c / z_c
    return float(u), float(v)


def pixel_horizon_v(pose: CameraPose) -> float:
    """Vertical pixel where the ground plane meets infinity (for sanity checks)."""
    return pose.image_h / 2.0 - pose.focal_px * math.tan(math.radians(pose.pitch_deg))


def pixel_to_ground(pose: CameraPose, u: float, v: float) -> tuple[float, float]:
    """Back-project a pixel onto the flat ground plane -> (forward_m, lateral_m)."""
    pitch = math.radians(pose.pitch_deg)
    f = pose.focal_px
    k = (v - pose.image_h / 2.0) / f
    denom = k * math.cos(pitch) - math.sin(pitch)
    if denom <= 1e-6:
        # Above the horizon: pin to a far but finite ground point.
        denom = 1e-6
    forward = pose.height_m * (math.cos(pitch) + k * math.sin(pitch)) / denom
    forward = max(1.0, min(forward, 400.0))
    z_c = forward * math.cos(pitch) - pose.height_m * math.sin(pitch)
    lateral = (u - pose.image_w / 2.0) / f * z_c
    return float(forward), float(lateral)


def pose_homography_pairs(
    pose: CameraPose,
    near_frac_v: float = 0.90,
    far_frac_v: float = 0.60,
    edge_frac: float = 0.90,
) -> tuple[list[list[float]], list[list[float]]]:
    """Build four ground-plane correspondences from a camera pose.

    Four trapezoid corners are chosen in pixel space (near-left, near-right, far-right,
    far-left), then back-projected onto the ground plane. This keeps the homography
    consistent with the pinhole pose and avoids the classic "near point is below the
    frame" failure.
    """
    horizon = pixel_horizon_v(pose)
    v_near = pose.image_h * near_frac_v
    v_far = min(pose.image_h * far_frac_v, horizon + pose.image_h * 0.10)
    v_far = max(v_far, horizon + 3.0)
    if v_near <= v_far + 4:
        v_near = min(pose.image_h - 3.0, v_far + pose.image_h * 0.18)
    u_l = pose.image_w * (0.5 - edge_frac / 2)
    u_r = pose.image_w * (0.5 + edge_frac / 2)
    pixels = [[u_l, v_near], [u_r, v_near], [u_r, v_far], [u_l, v_far]]
    gps: list[list[float]] = []
    for u, v in pixels:
        forward_m, lateral_m = pixel_to_ground(pose, u, v)
        dist = math.hypot(forward_m, lateral_m)
        bear = pose.heading_deg + math.degrees(math.atan2(lateral_m, forward_m))
        lat, lon = destination(pose.lat, pose.lon, bear, dist)
        gps.append([lon, lat])
    return [[round(u, 2), round(v, 2)] for u, v in pixels], gps


def fov_polygon(
    pose: CameraPose, radius_m: float = 45.0, steps: int = 9
) -> list[list[float]]:
    """Ground footprint of a camera FOV, as ``[[lon, lat], ...]`` starting at the camera."""
    poly = [[pose.lon, pose.lat]]
    half = pose.fov_deg / 2
    for i in range(steps + 1):
        bear = pose.heading_deg - half + (pose.fov_deg * i / steps)
        lat, lon = destination(pose.lat, pose.lon, bear, radius_m)
        poly.append([lon, lat])
    poly.append(poly[0])  # GeoJSON linear rings must be closed
    return [[round(x, 7), round(y, 7)] for x, y in poly]


class GroundHomography:
    """Pixel -> GPS projection for one camera, plus the inverse for debugging.

    The perspective transform is solved in local metres (not raw degrees) for numerical
    stability, then converted to WGS84 around the camera's own origin.
    """

    def __init__(self, pixel_pts: Sequence[Sequence[float]], gps_pts: Sequence[Sequence[float]]):
        if len(pixel_pts) != 4 or len(gps_pts) != 4:
            raise ValueError("exactly four pixel/gps pairs are required")
        self.pixel_pts = np.asarray(pixel_pts, dtype=np.float64)
        self.gps_pts = np.asarray(gps_pts, dtype=np.float64)
        self.lat0 = float(self.gps_pts[:, 1].mean())
        self.lon0 = float(self.gps_pts[:, 0].mean())
        self.m_per_deg_lat = math.pi * EARTH_R / 180.0
        self.m_per_deg_lon = self.m_per_deg_lat * math.cos(math.radians(self.lat0))
        metres = np.column_stack(
            (
                (self.gps_pts[:, 0] - self.lon0) * self.m_per_deg_lon,
                (self.gps_pts[:, 1] - self.lat0) * self.m_per_deg_lat,
            )
        )
        self.H = cv2.getPerspectiveTransform(
            self.pixel_pts.astype(np.float32), metres.astype(np.float32)
        )
        self.H_inv = np.linalg.inv(self.H)
        self.rmse_m = self._rmse_m()

    def _project_metres(self, x: float, y: float) -> tuple[float, float]:
        vec = np.array([x, y, 1.0], dtype=np.float64)
        out = self.H @ vec
        if abs(out[2]) < 1e-12:
            return float("nan"), float("nan")
        return float(out[0] / out[2]), float(out[1] / out[2])

    def project(self, x: float, y: float) -> tuple[float, float]:
        """Pixel ``(x, y)`` -> ``(lon, lat)``."""
        mx, my = self._project_metres(x, y)
        return self.lon0 + mx / self.m_per_deg_lon, self.lat0 + my / self.m_per_deg_lat

    def project_latlng(self, x: float, y: float) -> tuple[float, float]:
        """Pixel ``(x, y)`` -> ``(lat, lon)``."""
        lon, lat = self.project(x, y)
        return lat, lon

    def project_many(self, pts: Iterable[Sequence[float]]) -> np.ndarray:
        arr = np.asarray(list(pts), dtype=np.float64).reshape(-1, 1, 2)
        out = cv2.perspectiveTransform(arr.astype(np.float32), self.H).reshape(-1, 2)
        out[:, 0] = self.lon0 + out[:, 0] / self.m_per_deg_lon
        out[:, 1] = self.lat0 + out[:, 1] / self.m_per_deg_lat
        return out

    def _rmse_m(self) -> float:
        diffs = []
        for (x, y), (lon, lat) in zip(self.pixel_pts, self.gps_pts):
            mx, my = self._project_metres(x, y)
            ex = (lon - self.lon0) * self.m_per_deg_lon
            ey = (lat - self.lat0) * self.m_per_deg_lat
            diffs.append(math.hypot(mx - ex, my - ey))
        return float(math.sqrt(sum(d * d for d in diffs) / len(diffs)))

    def to_dict(self) -> dict:
        return {
            "pixel_pts": self.pixel_pts.round(2).tolist(),
            "gps_pts": [[round(float(a), 8), round(float(b), 8)] for a, b in self.gps_pts],
            "reprojection_rmse_m": round(self.rmse_m, 3),
        }


def solve_homography(
    pixel_pts: Sequence[Sequence[float]], gps_pts: Sequence[Sequence[float]]
) -> GroundHomography:
    return GroundHomography(pixel_pts, gps_pts)


def camera_from_config(cam: dict) -> GroundHomography:
    h = cam["homography"]
    return GroundHomography(h["pixel_pts"], h["gps_pts"])


def polyline_distance_m(points: Sequence[tuple[float, float]]) -> float:
    return sum(
        haversine_m(points[i][0], points[i][1], points[i + 1][0], points[i + 1][1])
        for i in range(len(points) - 1)
    )
