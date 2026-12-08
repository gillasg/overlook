"""Live-only anomaly monitor.

A background thread samples the live overlay every few seconds, updates one rolling
baseline per camera, and stores the newest z-scored anomalies. Replay tracks are never
used, so ``/api/anomalies`` cannot fire on cached footage.
"""

from __future__ import annotations

import threading
import time

from pipeline.anomaly import RollingBaseline

SAMPLE_INTERVAL_S = 5.0
ANOMALY_TTL_S = 90.0


class AnomalyMonitor:
    def __init__(
        self,
        *,
        window: int = 24,
        min_samples: int = 6,
        z_threshold: float = 2.5,
        interval_s: float = SAMPLE_INTERVAL_S,
    ):
        self.baseline = RollingBaseline(
            window=window, min_samples=min_samples, z_threshold=z_threshold
        )
        self.interval_s = interval_s
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._live = None
        self._cameras: dict[str, dict] = {}
        self._anomalies: list[dict] = []
        self._samples = 0
        self._last_sample_at: float | None = None
        self.error: str | None = None
        self.enabled = False

    def start(self, live, cameras: dict[str, dict]) -> None:
        if self.enabled:
            return
        self._live = live
        self._cameras = cameras
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="anomaly-monitor")
        self._thread.start()
        self.enabled = True

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
        self.enabled = False

    def _counts(self, snapshot: list[dict]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for track in snapshot:
            camera_id = track.get("camera_id")
            if not camera_id:
                continue
            counts[camera_id] = counts.get(camera_id, 0) + 1
        return counts

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                live = self._live
                if live is not None and getattr(live, "enabled", False):
                    now = time.time()
                    counts = self._counts(live.snapshot(None))
                    with self._lock:
                        fired = self.baseline.evaluate_counts(counts, now)
                        for camera_id, count in counts.items():
                            self.baseline.observe(camera_id, count, now)
                        self._samples += 1
                        self._last_sample_at = now
                        self.error = None
                        known = {a["camera_id"] for a in fired}
                        self._anomalies = [
                            a for a in self._anomalies if now - a["observed_at"] <= ANOMALY_TTL_S
                        ]
                        self._anomalies = [a for a in self._anomalies if a["camera_id"] not in known]
                        self._anomalies.extend(a.as_dict() for a in fired)
            except Exception as exc:  # noqa: BLE001
                self.error = str(exc)[:300]
            self._stop.wait(self.interval_s)

    def snapshot(self, cluster: str | None = None) -> dict:
        with self._lock:
            rows = []
            for anomaly in self._anomalies:
                cam = self._cameras.get(anomaly["camera_id"], {})
                if cluster not in (None, "all") and cam.get("cluster") != cluster:
                    continue
                rows.append(
                    {
                        **anomaly,
                        "camera_name": cam.get("name", anomaly["camera_id"]),
                        "cluster": cam.get("cluster"),
                        "live": True,
                        "label": "LIVE",
                    }
                )
            cameras = []
            for camera_id, cam in self._cameras.items():
                if cluster not in (None, "all") and cam.get("cluster") != cluster:
                    continue
                mean, std, n = self.baseline.stats(camera_id)
                if n == 0:
                    continue
                cameras.append(
                    {
                        "camera_id": camera_id,
                        "name": cam.get("name", camera_id),
                        "cluster": cam.get("cluster"),
                        "mean": round(mean, 2),
                        "std": round(std, 2),
                        "samples": n,
                        "history": list(self.baseline.history.get(camera_id, [])),
                    }
                )
            return {
                "generated_at": time.time(),
                "live_only": True,
                "enabled": self.enabled,
                "samples": self._samples,
                "last_sample_at": self._last_sample_at,
                "window": self.baseline.window,
                "min_samples": self.baseline.min_samples,
                "z_threshold": self.baseline.z_threshold,
                "cluster": cluster or "all",
                "anomalies": rows,
                "cameras": cameras,
                "error": self.error,
            }
