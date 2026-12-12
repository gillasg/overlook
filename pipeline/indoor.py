"""Calibrated indoor metre-space helpers.

Author: Angad Gill

Plan coordinates used everywhere in the indoor mode: ``x`` metres east from
the left edge of the floor plan, ``y`` metres south from the top edge (screen
coordinates, origin top-left). A compass ``heading_deg`` of 0 points north
(plan-up, -y) and increases clockwise, so a FOV cone edge at heading ``h``
and range ``r`` lands at ``(x + r*sin(h), y - r*cos(h))``. This matches the
Security console contract in ``docs/indoor-contract.md``.

Zones with ``measured: false`` are never reported as zero: every count for
them is ``None`` with status ``not_measured`` and display ``"Not measured"``.
"""

from __future__ import annotations

import math


def point_in_polygon(x: float, y: float, polygon: list[list[float]]) -> bool:
    """Ray-casting point-in-polygon test; points on an edge count as inside."""
    if len(polygon) < 3:
        return False
    # Boundary check first (within a small tolerance).
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        seg_len2 = dx * dx + dy * dy
        if seg_len2 <= 0:
            continue
        tt = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / seg_len2))
        px, py = x1 + tt * dx, y1 + tt * dy
        if math.hypot(x - px, y - py) <= 1e-9:
            return True
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y):
            x_at = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_at:
                inside = not inside
        j = i
    return inside


def polygon_area_m2(polygon: list[list[float]]) -> float:
    total = 0.0
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def polygon_bounds(polygon: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    return min(xs), min(ys), max(xs), max(ys)


def fov_polygon_m(
    x: float,
    y: float,
    heading_deg: float,
    fov_deg: float,
    range_m: float,
    steps: int = 12,
) -> list[list[float]]:
    """Ground footprint of a camera FOV cone in plan metres, closed ring."""
    half = math.radians(fov_deg) / 2.0
    base = math.radians(heading_deg)
    poly = [[round(float(x), 3), round(float(y), 3)]]
    for i in range(steps + 1):
        h = base - half + (2.0 * half) * i / steps
        poly.append(
            [
                round(float(x) + range_m * math.sin(h), 3),
                round(float(y) - range_m * math.cos(h), 3),
            ]
        )
    poly.append(poly[0])
    return poly


def coverage_fraction(
    zone_polygon: list[list[float]],
    camera_polygons: list[list[list[float]]],
    step_m: float = 0.5,
) -> float:
    """Fraction of a zone's area covered by at least one camera FOV polygon."""
    if not camera_polygons or not zone_polygon:
        return 0.0
    min_x, min_y, max_x, max_y = polygon_bounds(zone_polygon)
    inside_total = 0
    covered = 0
    y = min_y + step_m / 2.0
    while y < max_y:
        x = min_x + step_m / 2.0
        while x < max_x:
            if point_in_polygon(x, y, zone_polygon):
                inside_total += 1
                if any(point_in_polygon(x, y, cp) for cp in camera_polygons):
                    covered += 1
            x += step_m
        y += step_m
    return covered / inside_total if inside_total else 0.0


def zone_for_point(zones: list[dict], x: float, y: float) -> str | None:
    for zone in zones:
        if point_in_polygon(x, y, zone.get("polygon") or []):
            return str(zone.get("id"))
    return None


def group_track_points(detections: list[dict]) -> dict[str, list[dict]]:
    """Group flat detections into per-track sorted point lists."""
    tracks: dict[str, list[dict]] = {}
    for det in detections or []:
        tid = str(det.get("track_id") or det.get("person_id") or "")
        if not tid or det.get("t") is None or det.get("x") is None or det.get("y") is None:
            continue
        tracks.setdefault(tid, []).append(
            {"t": float(det["t"]), "x": float(det["x"]), "y": float(det["y"])}
        )
    for points in tracks.values():
        points.sort(key=lambda p: p["t"])
    return tracks


def people_at(
    tracks: dict[str, list[dict]], t_s: float, max_gap_s: float = 10.0
) -> list[dict]:
    """Interpolated person positions at ``t_s`` (plan metres).

    A person is present only between their first and last point, and segment
    gaps longer than ``max_gap_s`` are treated as unobserved rather than
    interpolated across.
    """
    out: list[dict] = []
    for tid, points in sorted(tracks.items()):
        if not points or t_s < points[0]["t"] or t_s > points[-1]["t"]:
            continue
        prev = points[0]
        pos = None
        for pt in points:
            if pt["t"] >= t_s:
                if pt["t"] == prev["t"]:
                    pos = (pt["x"], pt["y"])
                else:
                    gap = pt["t"] - prev["t"]
                    if gap <= max_gap_s and gap > 0:
                        f = (t_s - prev["t"]) / gap
                        pos = (
                            prev["x"] + (pt["x"] - prev["x"]) * f,
                            prev["y"] + (pt["y"] - prev["y"]) * f,
                        )
                    elif t_s - prev["t"] <= max_gap_s:
                        pos = (prev["x"], prev["y"])
                break
            prev = pt
        else:
            pos = (points[-1]["x"], points[-1]["y"])
        if pos is not None:
            out.append(
                {
                    "track_id": tid,
                    "person_id": tid,
                    "t": round(float(t_s), 3),
                    "x_m": round(float(pos[0]), 3),
                    "y_m": round(float(pos[1]), 3),
                    "x": round(float(pos[0]), 3),
                    "y": round(float(pos[1]), 3),
                }
            )
    return out


def _camera_down_at(camera: dict, t_s: float) -> bool:
    if camera.get("status") == "down":
        return True
    for start, end in camera.get("down_intervals_s") or []:
        if float(start) <= t_s < float(end):
            return True
    return False


def _camera_up_down_s(camera: dict, start_s: float, end_s: float) -> tuple[float, float]:
    down = 0.0
    if camera.get("status") == "down":
        return (0.0, max(0.0, end_s - start_s))
    for a, b in camera.get("down_intervals_s") or []:
        lo = max(start_s, float(a))
        hi = min(end_s, float(b))
        if hi > lo:
            down += hi - lo
    total = max(0.0, end_s - start_s)
    return (total - down, down)


def build_ops_report(
    zones: list[dict],
    cameras: list[dict],
    detections: list[dict],
    *,
    window_start_s: float = 0.0,
    window_minutes: float = 15.0,
    bucket_s: float = 60.0,
    site_id: str | None = None,
    generated_at_s: float | None = None,
) -> dict:
    """15-minute ops report: per-zone headcounts over time, entries/exits,
    peak occupancy and camera up/down time.

    Unmeasured zones always carry ``count: None`` / ``"Not measured"``.
    Measured-zone buckets outside the replay's observed time span, or with
    every covering camera down, are likewise ``not_measured`` — never zero.
    """
    tracks = group_track_points(detections)
    all_t = [p["t"] for pts in tracks.values() for p in pts]
    data_start = min(all_t) if all_t else None
    data_end = max(all_t) if all_t else None
    end_s = window_start_s + window_minutes * 60.0
    cam_by_id = {str(c.get("id")): c for c in cameras or []}

    zone_reports: list[dict] = []
    for zone in zones or []:
        zid = str(zone.get("id"))
        poly = zone.get("polygon") or []
        measured = bool(zone.get("measured", True))
        cam_ids = [str(c) for c in (zone.get("camera_ids") or [])]
        buckets: list[dict] = []
        peak: int | None = None
        measured_counts: list[int] = []
        n_buckets = int(math.ceil((end_s - window_start_s) / bucket_s)) if bucket_s else 0
        for i in range(n_buckets):
            b0 = window_start_s + i * bucket_s
            b1 = min(end_s, b0 + bucket_s)
            mid = (b0 + b1) / 2.0
            if not measured:
                buckets.append(
                    {
                        "t_start_s": round(b0, 3),
                        "t_end_s": round(b1, 3),
                        "count": None,
                        "status": "not_measured",
                        "display": "Not measured",
                        "reason": "zone_not_monitored",
                    }
                )
                continue
            if data_start is None or b1 <= data_start or b0 >= data_end:
                buckets.append(
                    {
                        "t_start_s": round(b0, 3),
                        "t_end_s": round(b1, 3),
                        "count": None,
                        "status": "not_measured",
                        "display": "Not measured",
                        "reason": "outside_replay_span",
                    }
                )
                continue
            if cam_ids and all(
                _camera_down_at(cam_by_id[c], mid) for c in cam_ids if c in cam_by_id
            ) and any(c in cam_by_id for c in cam_ids):
                buckets.append(
                    {
                        "t_start_s": round(b0, 3),
                        "t_end_s": round(b1, 3),
                        "count": None,
                        "status": "not_measured",
                        "display": "Not measured",
                        "reason": "covering_cameras_down",
                    }
                )
                continue
            # Occupancy, not throughput: max simultaneous headcount over the
            # observation instants inside this bucket.
            instants = sorted({pt["t"] for pts in tracks.values() for pt in pts if b0 <= pt["t"] < b1})
            count = 0
            for instant in instants:
                present_now = sum(
                    1
                    for person in people_at(tracks, instant)
                    if point_in_polygon(person["x_m"], person["y_m"], poly)
                )
                count = max(count, present_now)
            measured_counts.append(count)
            peak = count if peak is None else max(peak, count)
            buckets.append(
                {
                    "t_start_s": round(b0, 3),
                    "t_end_s": round(b1, 3),
                    "count": count,
                    "status": "measured",
                    "display": str(count),
                }
            )
        entries = exits = None
        if measured:
            entries = exits = 0
            for pts in tracks.values():
                prev_inside: bool | None = None
                for pt in pts:
                    inside = point_in_polygon(pt["x"], pt["y"], poly)
                    if prev_inside is False and inside and window_start_s <= pt["t"] < end_s:
                        entries += 1
                    if prev_inside is True and not inside and window_start_s <= pt["t"] < end_s:
                        exits += 1
                    prev_inside = inside
        mean = (
            round(sum(measured_counts) / len(measured_counts), 3) if measured_counts else None
        )
        zone_reports.append(
            {
                "zone_id": zid,
                "name": zone.get("name") or zid,
                "measured": measured,
                "coverage_status": "measured" if measured_counts else "not_measured",
                "polygon_m": poly,
                "camera_ids": cam_ids,
                "buckets": buckets,
                "peak_occupancy": peak,
                "mean_occupancy_measured_buckets": mean,
                "entries": entries,
                "exits": exits,
                "entries_exits_status": "derived_from_track_transitions"
                if measured
                else "not_measured",
            }
        )

    camera_reports: list[dict] = []
    for cam in cameras or []:
        up_s, down_s = _camera_up_down_s(cam, window_start_s, end_s)
        camera_reports.append(
            {
                "camera_id": str(cam.get("id")),
                "name": cam.get("name"),
                "status_at_window_end": "down"
                if _camera_down_at(cam, end_s - 1e-6)
                else "up",
                "up_s": round(up_s, 3),
                "down_s": round(down_s, 3),
                "down_intervals_s": cam.get("down_intervals_s") or [],
            }
        )

    return {
        "site_id": site_id,
        "generated_at_s": generated_at_s,
        "window_start_s": round(float(window_start_s), 3),
        "window_end_s": round(float(end_s), 3),
        "window_minutes": float(window_minutes),
        "bucket_s": float(bucket_s),
        "data_span_s": [data_start, data_end],
        "zones": zone_reports,
        "cameras": camera_reports,
        "totals": {
            "zones_measured": sum(1 for z in zone_reports if z["measured"]),
            "zones_not_measured": sum(1 for z in zone_reports if not z["measured"]),
            "peak_occupancy_measured_zones": max(
                (z["peak_occupancy"] for z in zone_reports if z["peak_occupancy"] is not None),
                default=None,
            ),
            "entries_measured_zones": sum(
                z["entries"] for z in zone_reports if z["entries"] is not None
            ),
            "exits_measured_zones": sum(
                z["exits"] for z in zone_reports if z["exits"] is not None
            ),
            "cameras_up": sum(1 for c in camera_reports if c["down_s"] == 0),
            "cameras_with_downtime": sum(1 for c in camera_reports if c["down_s"] > 0),
        },
        "notes": [
            "Bucket counts are the maximum simultaneous (instantaneous) headcount inside the zone polygon over observation instants in the bucket.",
            "Entries/exits count boundary transitions between consecutive observations of the same track.",
            "Not measured buckets are null by design and are never zero-filled.",
        ],
    }


def ops_report_summary(report: dict) -> dict:
    """Console-compatible summary (``opsReport15m`` shape)."""
    zones = []
    for z in report.get("zones") or []:
        if not z.get("measured") or z.get("peak_occupancy") is None:
            zones.append(
                {
                    "zone_id": z["zone_id"],
                    "name": z["name"],
                    "peak": None,
                    "mean": None,
                    "note": "Not measured",
                }
            )
        else:
            zones.append(
                {
                    "zone_id": z["zone_id"],
                    "name": z["name"],
                    "peak": z["peak_occupancy"],
                    "mean": z["mean_occupancy_measured_buckets"],
                }
            )
    start = report.get("window_start_s", 0.0)
    end = report.get("window_end_s", start)
    return {
        "window_label": f"T+{int(start // 60)}m-T+{int(end // 60)}m",
        "zones": zones,
        "highlights": [
            "Zones marked Not measured have no counts by design; they are excluded from totals.",
            "Peak occupancy is taken over measured buckets only.",
        ],
    }


def evaluate_reid_pairs(pairs: list[dict], tau_match: float, tau_reject: float) -> dict:
    """Calibrated cross-camera Re-ID scoring with an abstention band.

    ``similarity >= tau_match`` predicts a match, ``similarity <= tau_reject``
    predicts a non-match, and anything between is abstained. Precision is
    over non-abstained predicted matches; recall is over all true-positive
    pairs (an abstained true pair counts as missed). ``% abstained`` is over
    all scored pairs.
    """
    tp = fp = fn = 0
    abstained = 0
    for pair in pairs:
        sim = float(pair["similarity"])
        same = bool(pair["same"])
        if tau_reject < sim < tau_match:
            abstained += 1
            if same:
                fn += 1
            continue
        predicted = sim >= tau_match
        if predicted and same:
            tp += 1
        elif predicted and not same:
            fp += 1
        elif not predicted and same:
            fn += 1
    total = len(pairs)
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision is not None and recall is not None and (precision + recall)
        else None
    )
    return {
        "tau_match": float(tau_match),
        "tau_reject": float(tau_reject),
        "n_pairs": total,
        "tp": tp,
        "fp": fp,
        "fn_missed_or_abstained_positive": fn,
        "abstained": abstained,
        "abstained_pct": round(100.0 * abstained / total, 3) if total else None,
        "precision": round(precision, 6) if precision is not None else None,
        "recall": round(recall, 6) if recall is not None else None,
        "f1": round(f1, 6) if f1 is not None else None,
    }
