"""Rolling per-camera baselines and transparent z-score anomaly detection.

The detector is deliberately boring: keep the last ``window`` live counts for each camera,
compare the newest count to that rolling mean/std, and report the z-score. It only ever
receives live detections — replay counts never enter the history — so an alert cannot be
manufactured from cached footage.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

DEFAULT_WINDOW = 24
DEFAULT_MIN_SAMPLES = 6
DEFAULT_Z = 2.5
DEFAULT_STD_FLOOR = 0.75


@dataclass
class Anomaly:
    camera_id: str
    kind: str  # spike | drop
    count: int
    mean: float
    std: float
    z: float
    samples: int
    observed_at: float
    message: str
    severity: str = "watch"

    def as_dict(self) -> dict:
        return {
            "camera_id": self.camera_id,
            "kind": self.kind,
            "count": self.count,
            "mean": round(self.mean, 2),
            "std": round(self.std, 2),
            "z": round(self.z, 2),
            "samples": self.samples,
            "observed_at": self.observed_at,
            "message": self.message,
            "severity": self.severity,
        }


def _mean_std(values: list[int]) -> tuple[float, float]:
    n = len(values)
    if n == 0:
        return 0.0, 0.0
    mean = sum(values) / n
    if n < 2:
        return mean, 0.0
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    return mean, math.sqrt(max(0.0, var))


@dataclass
class RollingBaseline:
    window: int = DEFAULT_WINDOW
    min_samples: int = DEFAULT_MIN_SAMPLES
    z_threshold: float = DEFAULT_Z
    std_floor: float = DEFAULT_STD_FLOOR
    history: dict[str, deque] = field(default_factory=dict)
    last_observed: dict[str, float] = field(default_factory=dict)

    def observe(self, camera_id: str, count: int, now: float) -> None:
        series = self.history.setdefault(camera_id, deque(maxlen=self.window))
        series.append(int(count))
        self.last_observed[camera_id] = now

    def stats(self, camera_id: str) -> tuple[float, float, int]:
        values = list(self.history.get(camera_id, []))
        if not values:
            return 0.0, 0.0, 0
        mean, std = _mean_std(values)
        return mean, max(std, self.std_floor), len(values)

    def evaluate(self, camera_id: str, count: int, now: float) -> Anomaly | None:
        mean, std, samples = self.stats(camera_id)
        if samples < self.min_samples:
            return None
        z = (count - mean) / std if std > 0 else 0.0
        if abs(z) < self.z_threshold:
            return None
        if z > 0:
            kind = "spike"
            message = f"{count} active on {camera_id}, {z:+.1f}σ over a {mean:.1f} baseline"
            severity = "alert" if z >= self.z_threshold + 1.5 else "watch"
        else:
            if mean < 2.0:
                return None
            kind = "drop"
            message = f"{count} active on {camera_id}, {z:+.1f}σ below a {mean:.1f} baseline"
            severity = "watch"
        return Anomaly(
            camera_id=camera_id,
            kind=kind,
            count=int(count),
            mean=mean,
            std=std,
            z=z,
            samples=samples,
            observed_at=now,
            message=message,
            severity=severity,
        )

    def evaluate_counts(
        self, counts: dict[str, int], now: float, *, observe_first: bool = False
    ) -> list[Anomaly]:
        anomalies = []
        for camera_id, count in counts.items():
            if observe_first:
                self.observe(camera_id, count, now)
            anomaly = self.evaluate(camera_id, count, now)
            if anomaly:
                anomalies.append(anomaly)
        anomalies.sort(key=lambda a: -abs(a.z))
        return anomalies

    def reset(self) -> None:
        self.history.clear()
        self.last_observed.clear()
