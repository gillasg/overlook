import time

from pipeline.anomaly import RollingBaseline
from server.anomaly import AnomalyMonitor

NOW = 1_800_000_000.0


def warm(series, value=3):
    base = RollingBaseline(window=12, min_samples=5, z_threshold=2.5)
    for i, count in enumerate([value] * 6):
        base.observe("cam-a", count, NOW + i)
    return base


def test_warmup_never_flags():
    base = RollingBaseline(window=12, min_samples=5)
    for i in range(4):
        base.observe("cam-a", 10, NOW + i)
        assert base.evaluate("cam-a", 50, NOW + i) is None


def test_spike_flags_with_transparent_zscores():
    base = warm([3] * 6)
    anomaly = base.evaluate("cam-a", 12, NOW + 6)
    assert anomaly.kind == "spike"
    assert anomaly.count == 12
    assert anomaly.mean == 3.0
    assert anomaly.z > 2.5
    assert anomaly.severity in ("watch", "alert")
    payload = anomaly.as_dict()
    assert payload["z"] > 2.5 and payload["samples"] == 6


def test_drop_flags_only_when_baseline_is_busy():
    base = warm([5] * 6, value=5)
    anomaly = base.evaluate("cam-a", 0, NOW + 6)
    assert anomaly.kind == "drop" and anomaly.z < 0

    quiet = warm([1] * 6, value=1)
    assert quiet.evaluate("cam-a", 0, NOW + 6) is None


def test_std_floor_prevents_divide_by_zero():
    base = RollingBaseline(window=8, min_samples=4, z_threshold=2.0, std_floor=0.75)
    for i in range(4):
        base.observe("cam-a", 3, NOW + i)
    mean, std, samples = base.stats("cam-a")
    assert mean == 3.0
    assert std == 0.75
    assert base.evaluate("cam-a", 3, NOW + 4) is None
    assert base.evaluate("cam-a", 5, NOW + 4) is not None


def test_evaluate_counts_sorts_by_absolute_z():
    base = RollingBaseline(window=10, min_samples=4, z_threshold=1.0, std_floor=0.5)
    for i in range(5):
        base.observe("a", 2, NOW + i)
        base.observe("b", 2, NOW + i)
    anomalies = base.evaluate_counts({"a": 4, "b": 8}, NOW + 5)
    assert [a.camera_id for a in anomalies] == ["b", "a"]


def test_history_is_bounded_and_reset():
    base = RollingBaseline(window=3)
    for i in range(10):
        base.observe("cam-a", i, NOW + i)
    assert list(base.history["cam-a"]) == [7, 8, 9]
    base.reset()
    assert base.history == {}
    assert base.stats("cam-a") == (0.0, 0.0, 0)


def test_monitor_disabled_returns_honest_empty_snapshot():
    monitor = AnomalyMonitor()
    data = monitor.snapshot("all")
    assert data["live_only"] is True
    assert data["enabled"] is False
    assert data["anomalies"] == []
    assert data["cameras"] == []


def test_monitor_counts_only_live_tracks(monkeypatch):
    monitor = AnomalyMonitor(window=12, min_samples=3, z_threshold=2.0)

    class FakeLive:
        enabled = True

        def __init__(self):
            self.value = 2

        def snapshot(self, cluster=None):
            return [
                {"camera_id": "cam-a", "id": f"live:{i}", "class_name": "person"}
                for i in range(self.value)
            ]

    live = FakeLive()
    monitor._live = live
    monitor._cameras = {"cam-a": {"name": "Cam A", "cluster": "test"}}
    # Drive the sampling loop directly, without starting the thread.
    for value in [2, 2, 2]:
        live.value = value
        now = time.time()
        mon = monitor
        counts = mon._counts(live.snapshot(None))
        fired = mon.baseline.evaluate_counts(counts, now)
        for camera_id, count in counts.items():
            mon.baseline.observe(camera_id, count, now)
        mon._anomalies.extend(a.as_dict() for a in fired)
        mon._samples += 1
    live.value = 9
    counts = monitor._counts(live.snapshot(None))
    fired = monitor.baseline.evaluate_counts(counts, time.time())
    monitor._anomalies.extend(a.as_dict() for a in fired)
    data = monitor.snapshot("test")
    assert data["anomalies"]
    assert data["anomalies"][0]["camera_name"] == "Cam A"
    assert data["anomalies"][0]["label"] == "LIVE"
    assert data["anomalies"][0]["z"] > 2.0
