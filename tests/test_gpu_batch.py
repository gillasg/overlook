"""On-demand GPU burst: passive safety, single-flight endpoint, trap runner, ingest.

Offline by construction: a fake colab-acct executor stands in for the CLI,
so no test here can allocate a GPU, touch the network, or load torch.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

os.environ["OVERLOOK_LIVE"] = "0"

ROOT = Path(__file__).resolve().parents[1]
USAGE_ZERO = "Current balance: 42.00 compute units\nUsage rate: 0.00/hr\nActive assignments: 0\n"


class FakeColab:
    """Scripted colab-acct stand-in recording every command it receives."""

    def __init__(self, *, fail_gpu=(), fail_exec=False):
        self.calls: list[list[str]] = []
        self.fail_gpu = set(fail_gpu)
        self.fail_exec = fail_exec

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        action = cmd[2] if len(cmd) > 2 else ""
        if action == "usage":
            return 0, USAGE_ZERO
        if action == "new":
            gpu = cmd[-1]
            return (1, "congested") if gpu in self.fail_gpu else (0, "session created")
        if action == "exec":
            return (1, "boom") if self.fail_exec else (0, "GPU_BURST_DONE")
        return 0, "ok"

    def actions(self):
        return [c[2] for c in self.calls if len(c) > 2]


# --------------------------------------------------------------------------
# Passive safety: import + status reads allocate nothing
# --------------------------------------------------------------------------


def test_import_is_passive_no_torch_no_subprocess():
    code = (
        "import sys; import pipeline.gpu_burst; import server.gpu_batch;"
        "assert 'torch' not in sys.modules, 'torch loaded at import'"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT), env=env
    )
    assert proc.returncode == 0, proc.stderr


def test_status_and_unconfirmed_post_never_start_a_burst(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import server.gpu_batch as gpu_batch

    started = []
    monkeypatch.setattr(gpu_batch, "_run_in_thread", lambda *a: started.append(a))

    app = FastAPI()
    app.include_router(gpu_batch.router)
    client = TestClient(app)

    status = client.get("/api/gpu/status")
    assert status.status_code == 200
    body = status.json()
    assert body["running"] is False
    assert "0 CU" in body["passive_gpu_burn"]

    refused = client.post("/api/gpu/run-batch", json={"account": "default"})
    assert refused.status_code == 400
    assert "confirm" in refused.json()["detail"]

    refused_acct = client.post(
        "/api/gpu/run-batch", json={"confirm": True, "account": "someone-else"}
    )
    assert refused_acct.status_code == 400
    assert started == []
    assert client.get("/api/gpu/status").json()["running"] is False


def test_concurrent_post_is_409(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import server.gpu_batch as gpu_batch

    release = threading.Event()

    def blocking(run_id, payload):
        release.wait(timeout=10)

    monkeypatch.setattr(gpu_batch, "_run_in_thread", blocking)
    app = FastAPI()
    app.include_router(gpu_batch.router)
    client = TestClient(app)
    try:
        first = client.post("/api/gpu/run-batch", json={"confirm": True})
        assert first.status_code == 202
        second = client.post("/api/gpu/run-batch", json={"confirm": True})
        assert second.status_code == 409
        assert client.get("/api/gpu/status").json()["running"] is True
    finally:
        release.set()


def test_gpu_search_uses_real_rows_and_fake_embedder(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import server.gpu_batch as gpu_batch
    from pipeline.live_store import TrackEventStore
    from pipeline.track_events import TrackEvent

    db = tmp_path / "track_events.db"
    store = TrackEventStore(db)
    store.record(
        TrackEvent(
            cam_id="shibuya-center-gai-arch",
            track_id=1,
            ts=1.0,
            class_name="person",
            bbox=[0, 0, 10, 20],
            siglip_vec=[1.0, 0.0],
        ),
        provenance="real",
    )
    # A later detector-only frame of the same track must not shadow the vec.
    store.record(
        TrackEvent(
            cam_id="shibuya-center-gai-arch",
            track_id=1,
            ts=2.0,
            class_name="person",
            bbox=[1, 0, 11, 20],
        ),
        provenance="detector-only",
    )
    store.close()

    class FakeEmbedder:
        resolved_model = "fake-siglip2"

        def embed_text(self, query):
            return np.array([1.0, 0.0], dtype="float32")

    monkeypatch.setattr(gpu_batch, "BURST_DB", db)
    monkeypatch.setattr(gpu_batch, "embedder_factory", lambda: FakeEmbedder())
    monkeypatch.setattr(gpu_batch, "_text_embedder", None)

    app = FastAPI()
    app.include_router(gpu_batch.router)
    with TestClient(app) as client:
        resp = client.get("/api/gpu/search", params={"q": "person walking"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert body["results"][0]["cam_id"] == "shibuya-center-gai-arch"
    assert body["results"][0]["provenance"] == "real"
    assert body["results"][0]["score"] == pytest.approx(1.0)


# --------------------------------------------------------------------------
# Runner trap: stop + verify-zero-twice on success AND failure
# --------------------------------------------------------------------------


def test_runner_stops_and_verifies_twice_on_success(tmp_path):
    from pipeline.gpu_burst import BurstRunner

    fake = FakeColab()
    runner = BurstRunner(executor=fake, verify_delay_s=0, log=lambda m: None)
    summary = runner.run_burst(
        gpu="L4", cams=["ts-dot-053e8995"], local_dir=tmp_path, build=False, tarball=tmp_path / "x.tgz"
    )
    assert summary["error"] is None
    assert summary["gpu"] == "L4"
    assert summary["active_zero_verified"] is True
    assert summary["verify_checks"] == [0, 0]
    actions = fake.actions()
    assert actions.count("stop") == 1
    assert actions.index("stop") > actions.index("exec")
    # usage: once before + twice after stop
    assert actions.count("usage") == 3


def test_runner_stops_on_exec_failure_and_falls_back_gpu(tmp_path):
    from pipeline.gpu_burst import BurstRunner

    fake = FakeColab(fail_gpu={"L4"}, fail_exec=True)
    runner = BurstRunner(executor=fake, verify_delay_s=0, log=lambda m: None)
    summary = runner.run_burst(
        gpu="L4", cams=["ts-dot-053e8995"], local_dir=tmp_path, build=False, tarball=tmp_path / "x.tgz"
    )
    assert summary["gpu"] == "T4"  # L4 congested -> fallback created the session
    assert summary["error"] and "exec failed" in summary["error"]
    assert summary["active_zero_verified"] is True
    assert "stop" in fake.actions()


def test_runner_refuses_when_assignments_already_active(tmp_path):
    from pipeline.gpu_burst import BurstRunner

    calls = []

    def busy(cmd):
        calls.append(cmd)
        return 0, "Current balance: 1.0\nActive assignments: 1\n"

    runner = BurstRunner(executor=busy, verify_delay_s=0, log=lambda m: None)
    summary = runner.run_burst(local_dir=tmp_path, build=False)
    assert summary["error"] and "refusing" in summary["error"]
    assert all(c[2] == "usage" for c in calls)  # never created/touched a session


# --------------------------------------------------------------------------
# Ingest: real rows land in the SQLite store with honest provenance
# --------------------------------------------------------------------------


def _burst_events() -> list[dict]:
    pose = [[float(i), float(i), 0.9] for i in range(17)]
    return [
        {
            "cam_id": "ts-dot-053e8995",
            "track_id": 3,
            "ts": 1700000000.0,
            "class_name": "person",
            "bbox": [10.0, 20.0, 60.0, 120.0],
            "pose": pose,
            "siglip_vec": [1.0, 0.0],
            "dino_vec": [0.0, 1.0],
            "confidence": 0.9,
            "frame_size": [352, 240],
            "frame_file": "frame_000.jpg",
            "vlm_note": {"summary": "A person crossing the street.", "available": True},
        },
        {
            "cam_id": "ts-dot-053e8995",
            "track_id": 4,
            "ts": 1700000001.0,
            "class_name": "car",
            "bbox": [100.0, 90.0, 200.0, 140.0],
            "pose": None,
            "siglip_vec": None,
            "dino_vec": None,
            "confidence": 0.8,
            "frame_size": [352, 240],
            "frame_file": "frame_000.jpg",
        },
        {"cam_id": "ts-dot-053e8995", "track_id": 5, "ts": 1.0, "class_name": "person"},
    ]


def test_ingest_counts_provenance_and_skips_garbage(tmp_path):
    from pipeline.gpu_ingest import ingest_events

    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(_burst_events()))
    db = tmp_path / "track_events.db"
    report = ingest_events(events_path, db_path=db, embed_index=False)
    assert report["ingested"] == 2
    assert report["skipped_invalid"] == 1
    assert report["provenance"] == {"real": 1, "detector-only": 1}
    assert report["per_cam"] == {"ts-dot-053e8995": 2}

    conn = sqlite3.connect(str(db))
    rows = conn.execute(
        "SELECT track_id, provenance, siglip_vec_json FROM track_events ORDER BY track_id"
    ).fetchall()
    conn.close()
    assert rows[0][1] == "real" and rows[0][2] is not None
    assert rows[1][1] == "detector-only" and rows[1][2] is None


def test_ingest_appends_index_items_in_index_space(tmp_path):
    from pipeline.gpu_ingest import ingest_events

    frame = ROOT / "data" / "samples" / "ts-dot-053e8995" / "frame_000.jpg"
    if not frame.exists():
        pytest.skip("sample frames not present in this checkout")

    class FakeEmbedder:
        def embed_images(self, crops, batch_size=8):
            return np.tile(np.array([[1.0, 0.0, 0.0, 0.0]], dtype="float32"), (len(crops), 1))

    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(_burst_events()))
    index_path = tmp_path / "search_index.json"
    index_path.write_text(json.dumps({"model": "fake-index-model", "items": []}))
    report = ingest_events(
        events_path,
        db_path=tmp_path / "track_events.db",
        index_path=index_path,
        embedder_factory=lambda: FakeEmbedder(),
    )
    assert report["index"]["added"] == 2
    data = json.loads(index_path.read_text())
    ids = {item["track_id"] for item in data["items"]}
    assert ids == {"ts-dot-053e8995:gpu3", "ts-dot-053e8995:gpu4"}
    assert data["model"] == "fake-index-model"  # index space untouched by SigLIP2 vecs
    assert all(len(item["embedding"]) == 4 for item in data["items"])
