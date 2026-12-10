"""Overlook CLI: offline catalog, mocked API, JSON/table rendering, GPU gate.

Everything here is offline by construction: catalog tests use ``--offline``
against a tmp fixture root, API tests use a fake client injected through
``main(api_client_factory=...)``. No test touches the network, starts the
service, or can allocate a GPU.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("OVERLOOK_LIVE", "0")

from cli.api import ApiError  # noqa: E402
from cli.main import build_gpu_plan, main  # noqa: E402


# --------------------------------------------------------------------- fixtures


def _write_fixture_root(root: Path) -> Path:
    (root / "config").mkdir(parents=True)
    (root / "data" / "tracks").mkdir(parents=True)
    (root / "data" / "samples" / "tokyo-cross").mkdir(parents=True)

    def cam(cid, name, kind, verified=True, pose=None):
        return {
            "id": cid,
            "name": name,
            "operator": "Fixture Op",
            "source": {
                "kind": kind,
                "fps": 30,
                "verified_live": verified,
                "watch_url": f"https://example.test/{cid}",
            },
            "lat": 35.69,
            "lon": 139.70,
            "heading_deg": 10,
            "fov_deg": 60,
            "pose": pose or {"image_w": 1920, "image_h": 1080},
        }

    (root / "config" / "clusters.json").write_text(
        json.dumps(
            {
                "clusters": {
                    "shinjuku-mini": {
                        "name": "Shinjuku Mini",
                        "city": "Tokyo",
                        "country": "JP",
                        "center": {"lat": 35.69, "lon": 139.70},
                        "corridor_m": 500,
                        "camera_count": 2,
                        "description": "fixture",
                        "cameras": [
                            cam("tokyo-cross", "Tokyo Crossing", "youtube_hls"),
                            cam("tokyo-side", "Tokyo Side", "youtube_hls", verified=False),
                        ],
                    },
                    "santa-ana-mini": {
                        "name": "Santa Ana Mini",
                        "city": "Santa Ana",
                        "country": "US",
                        "center": {"lat": 33.79, "lon": -117.89},
                        "corridor_m": 900,
                        "camera_count": 1,
                        "description": "fixture",
                        "cameras": [cam("ca-freeway", "Freeway 1", "caltrans_hls", pose={"image_w": 1280, "image_h": 720})],
                    },
                }
            }
        )
    )
    (root / "data" / "global_catalog.json").write_text(
        json.dumps(
            {
                "fetched_at": 1700000000,
                "clusters": [
                    {
                        "id": "finland-mini",
                        "name": "Helsinki Mini",
                        "city": "Helsinki",
                        "country": "FI",
                        "center": {"lat": 60.17, "lon": 24.94},
                        "camera_count": 2,
                    }
                ],
                "cameras": [
                    {
                        "id": "fi-1",
                        "name": "Road 1",
                        "operator": "Fixture FI",
                        "cluster": "finland-mini",
                        "source": {"kind": "digitraffic_jpeg", "verified_live": True, "fps": 0.2},
                        "lat": 60.1,
                        "lon": 24.9,
                        "heading_deg": 0,
                        "fov_deg": 52.0,
                    },
                    {
                        "id": "fi-2",
                        "name": "Road 2",
                        "operator": "Fixture FI",
                        "cluster": "finland-mini",
                        "source": {"kind": "digitraffic_jpeg", "verified_live": True, "fps": 0.2},
                        "lat": 60.2,
                        "lon": 24.95,
                        "heading_deg": 0,
                        "fov_deg": 52.0,
                    },
                ],
            }
        )
    )
    (root / "data" / "tracks" / "replay.jsonl").write_text(
        json.dumps(
            {
                "generated_at": 1700000000,
                "tracks": [
                    {"id": "tokyo-cross:1", "entity_id": "tokyo-cross:1", "camera_id": "tokyo-cross", "cluster": "shinjuku-mini", "class_name": "person", "confidence": 0.9, "started_at": 1700000000.0, "duration": 5.0},
                    {"id": "tokyo-cross:2", "entity_id": "tokyo-cross:2", "camera_id": "tokyo-cross", "cluster": "shinjuku-mini", "class_name": "car", "confidence": 0.8, "started_at": 1700000010.0, "duration": 4.0},
                    {"id": "ca-freeway:1", "entity_id": "ca-freeway:1", "camera_id": "ca-freeway", "cluster": "santa-ana-mini", "class_name": "car", "confidence": 0.7, "started_at": 1700000020.0, "duration": 3.0},
                ],
                "entities": [{"entity_id": "E1", "track_ids": ["tokyo-cross:1"]}],
                "trajectories": [{"entity_id": "E1"}],
                "stats": {"tracks": 3, "persons": 1, "vehicles": 2},
            }
        )
    )
    (root / "data" / "tracks" / "search_index.json").write_text(
        json.dumps(
            {
                "model": "fixture-model",
                "items": [
                    {"track_id": "tokyo-cross:1", "entity_id": "tokyo-cross:1", "camera_id": "tokyo-cross", "cluster": "shinjuku-mini", "class_name": "person", "t": 1700000003.0, "lat": 35.69, "lon": 139.70, "crop": "fixture/1.jpg", "embedding": [0.0], "attrs": {"colors": {"red": 0.6, "black": 0.2}, "dominant": ["red"]}},
                    {"track_id": "tokyo-cross:2", "entity_id": "tokyo-cross:2", "camera_id": "tokyo-cross", "cluster": "shinjuku-mini", "class_name": "car", "t": 1700000013.0, "lat": 35.69, "lon": 139.70, "crop": "fixture/2.jpg", "embedding": [0.0], "attrs": {"colors": {"blue": 0.7}, "dominant": ["blue"]}},
                    {"track_id": "ca-freeway:1", "entity_id": "ca-freeway:1", "camera_id": "ca-freeway", "cluster": "santa-ana-mini", "class_name": "car", "t": 1700000023.0, "lat": 33.79, "lon": -117.89, "crop": "fixture/3.jpg", "embedding": [0.0], "attrs": {"colors": {"gray": 0.9}, "dominant": ["gray"]}},
                ],
            }
        )
    )
    (root / "data" / "status.json").write_text(
        json.dumps({"cameras": {"tokyo-cross": {"state": "online"}}})
    )
    (root / "data" / "samples" / "tokyo-cross" / "still.jpg").write_bytes(b"\xff\xd8\xff\xe0fixture-still")

    db = root / "data" / "track_events.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE track_events (
            id INTEGER PRIMARY KEY, cam_id TEXT, track_id INTEGER, ts REAL,
            class_name TEXT, bbox_json TEXT, pose_json TEXT, siglip_vec_json TEXT,
            dino_vec_json TEXT, zone_id TEXT, vlm_note_json TEXT, confidence REAL,
            frame_size_json TEXT, schema TEXT, provenance TEXT, recorded_at REAL
        )
        """
    )
    rows = [
        (1, "tokyo-cross", 1, 1700000100.0, "person", "[0,0,10,20]", "[[0,0,0.9]]", "[1.0,0.0]", "[0.0,1.0]", None, None, 0.9, "[1920,1080]", "track-event-v1", "real", 1700000101.0),
        (2, "tokyo-cross", 2, 1700000200.0, "car", "[1,1,5,5]", None, None, None, None, None, 0.5, "[1920,1080]", "track-event-v1", "mock", 1700000201.0),
        (3, "ca-freeway", 7, 1700000300.0, "car", "[2,2,6,6]", None, None, None, None, None, 0.4, "[1280,720]", "track-event-v1", "detector-only", 1700000301.0),
    ]
    conn.executemany("INSERT INTO track_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return root


@pytest.fixture()
def fx_root(tmp_path):
    return _write_fixture_root(tmp_path / "overlook-fixture")


def run_cli(capsys, root, argv, factory=None):
    code = main(["--root", str(root), *argv], api_client_factory=factory)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


class FakeApiClient:
    """Canned service double; records every call, never touches a socket."""

    def __init__(self, up=True):
        self.up = up
        self.get_calls = []
        self.post_calls = []
        self.delete_calls = []

    def ping(self, timeout=None):
        return self.up

    def get(self, path, params=None, timeout=None):
        self.get_calls.append((path, params or {}))
        if not self.up:
            from cli.api import ApiUnavailable

            raise ApiUnavailable("fake is down")
        if path == "/api/health":
            return {"ok": True, "mode": "replay", "cameras": 46, "clusters": 5, "tracks": 86, "entities": 3, "trajectories": 3}
        if path == "/api/cameras":
            return {
                "cameras": [
                    {"id": "api-tokyo", "name": "API Tokyo", "operator": "Op", "cluster": "shinjuku-mini", "cluster_name": "Shinjuku Mini", "city": "Tokyo", "lat": 35.69, "lon": 139.7, "heading_deg": 10, "fov_deg": 60, "source_kind": "youtube_hls", "resolution": "1920x1080", "fps": 30, "online": True, "feed_verified_live": True, "feed_state": "LIVE", "provenance": "live overlay frame"},
                    {"id": "api-ca", "name": "API CA", "operator": "Op", "cluster": "santa-ana-mini", "city": "Santa Ana", "lat": 33.79, "lon": -117.89, "heading_deg": 0, "fov_deg": 50, "source_kind": "caltrans_hls", "online": True, "feed_verified_live": True, "feed_state": "ARCHIVE"},
                ],
                "count": 2,
            }
        if path == "/api/clusters":
            return {"clusters": [{"id": "shinjuku-mini", "name": "Shinjuku Mini", "city": "Tokyo", "country": "JP", "camera_count": 1}, {"id": "santa-ana-mini", "name": "Santa Ana Mini", "city": "Santa Ana", "country": "US", "camera_count": 1}], "default": "shinjuku-mini"}
        if path.startswith("/api/clusters/"):
            cid = path.rsplit("/", 1)[-1]
            if cid == "shinjuku-mini":
                return {"id": cid, "name": "Shinjuku Mini", "city": "Tokyo", "country": "JP", "camera_count": 1, "cameras": [{"id": "api-tokyo", "name": "API Tokyo", "source_kind": "youtube_hls"}]}
            raise ApiError(404, f"unknown cluster {cid}")
        if path.startswith("/api/cameras/") and path.endswith("/timeline"):
            return {"camera_id": "api-tokyo", "tracks": [{"track_id": "api-tokyo:1", "started_at": 1700000000.0, "class_name": "person", "source": "live"}], "count": 1}
        if path == "/api/search":
            return {"query": (params or {}).get("q"), "results": [{"track_id": "api-track:1", "camera_id": "api-tokyo", "cluster": "shinjuku-mini", "class_name": "person", "score": 0.9, "source": "live", "match_reasons": ["person"]}], "counts": {"live": 1, "archive": 0, "total": 1}}
        if path == "/api/tracks":
            return {"mode": "replay", "cluster": (params or {}).get("cluster") or "all", "tracks": [{"id": "api-track:1", "camera_id": "api-tokyo", "cluster": "shinjuku-mini", "class_name": "person", "confidence": 0.9, "active": True, "label": "LIVE"}], "stats": {"active": 1, "persons": 1, "vehicles": 0, "total": 1, "entities": 1, "trajectories": 0}}
        if path == "/api/track-events":
            return {"enabled": False, "events": [{"id": 42, "cam_id": "api-tokyo", "camera_id": "api-tokyo", "track_id": 1, "ts": 1700000400.0, "class_name": "person", "bbox": [0, 0, 10, 20], "confidence": 0.88, "provenance": "real", "siglip_vec": [1.0, 2.0, 3.0]}], "count": 1}
        if path == "/api/alerts":
            return {
                "rules": [
                    {"id": "crowd-surge", "name": "Crowd surge", "type": "crowd_threshold", "enabled": True, "threshold": 8, "class_name": "person", "camera_id": "all", "query": None},
                    {"id": "gate-watch", "name": "Gate watch", "type": "dwell", "enabled": False, "threshold": 20, "class_name": "any", "camera_id": "api-tokyo", "query": None},
                ],
                "events": [],
            }
        if path.startswith("/api/tracks/"):
            tid = path.rsplit("/", 1)[-1]
            if tid == "api-track:1":
                return {"id": tid, "camera_id": "api-tokyo", "camera_name": "API Tokyo", "class_name": "person", "confidence": 0.9, "source": "live", "duration": 4.2, "entity_id": "E1", "started_at": 1700000000.0, "path": [{"camera_id": "api-tokyo", "camera_name": "API Tokyo", "confidence": 0.9, "started_at": 1700000000.0}]}
            raise ApiError(404, f"unknown track {tid}")
        if path.endswith("/telemetry"):
            cid = path.split("/")[3]
            if cid == "api-tokyo":
                return {
                    "camera": {"id": cid, "name": "API Tokyo", "status_label": "Live now", "online": True, "resolution": "1920x1080"},
                    "telemetry": {"resolution": "1920x1080", "frame_source": "live"},
                    "detections": [{"track_id": "api-tokyo:1", "class_name": "person", "confidence": 0.91, "source": "live", "age_s": 2.0}],
                }
            raise ApiError(404, f"unknown camera {cid}")
        if path == "/api/alerts/events":
            return {"events": [{"id": "a1", "ts": 1700000500.0, "rule_id": "r1", "camera_id": "api-tokyo", "type": "crowd_threshold", "message": "crowd"}], "count": 1}
        if path == "/api/gpu/status":
            return {"running": False, "current": None, "last_result": None, "allowed_account": "default", "passive_gpu_burn": "0 CU by construction"}
        if path == "/api/stats":
            return {"health": {"ok": True, "cameras": 46, "clusters": 5}, "stats": {"persons": 3, "vehicles": 4, "total": 7}, "camera_total": 46}
        if path.startswith("/api/cameras/"):
            cid = path.rsplit("/", 1)[-1]
            if cid == "api-tokyo":
                return {"id": cid, "name": "API Tokyo", "operator": "Op", "cluster": "shinjuku-mini", "city": "Tokyo", "lat": 35.69, "lon": 139.7, "source_kind": "youtube_hls", "online": True}
            raise ApiError(404, f"unknown camera {cid}")
        raise ApiError(404, f"no fake route for {path}")

    def post(self, path, payload, timeout=None):
        self.post_calls.append((path, payload))
        if not self.up:
            from cli.api import ApiUnavailable

            raise ApiUnavailable("fake is down")
        if path == "/api/gpu/run-batch":
            if not payload.get("confirm"):
                raise ApiError(400, "explicit trigger required")
            return {"run_id": "run123", "status": "running", "gpu_requested": payload.get("gpu", "L4"), "note": "on-demand only"}
        if path == "/api/alerts":
            return {"id": "cli-rule", "enabled": True, **payload}
        if path == "/api/byo":
            if not str(payload.get("url", "")).startswith("rtsp://"):
                raise ApiError(400, "url must be rtsp:// or rtsps://")
            return {
                "id": "byo-abc123",
                "name": payload.get("name"),
                "url": "rtsp://***@192.168.1.20:554/s1",
                "lat": payload.get("lat"),
                "lon": payload.get("lon"),
                "status": "pending",
                "status_label": "Added locally, not ingested yet",
            }
        raise ApiError(404, f"no fake route for {path}")

    def delete(self, path, timeout=None):
        self.delete_calls.append((path,))
        if not self.up:
            from cli.api import ApiUnavailable

            raise ApiUnavailable("fake is down")
        if path.startswith("/api/alerts/"):
            return {"deleted": path.rsplit("/", 1)[-1]}
        raise ApiError(404, f"no fake route for {path}")

    def get_bytes(self, path, params=None, timeout=None):
        self.get_calls.append((path, params or {}))
        if not self.up:
            from cli.api import ApiUnavailable

            raise ApiUnavailable("fake is down")
        return b"\xff\xd8\xff\xe0fake-jpeg", "image/jpeg"


def factory_for(fake):
    return lambda args: fake


# ------------------------------------------------------------------------ help


def test_help_lists_every_command(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for cmd in ("cameras", "clusters", "search", "snapshot", "detect", "track", "tripwires", "events", "watch", "stats", "health", "gpu-batch"):
        assert cmd in out


@pytest.mark.parametrize(
    "cmd", ["cameras", "clusters", "search", "snapshot", "detect", "track", "tripwires", "events", "watch", "stats", "health", "gpu-batch"]
)
def test_each_subcommand_help(capsys, cmd):
    with pytest.raises(SystemExit) as excinfo:
        main([cmd, "--help"])
    assert excinfo.value.code == 0
    assert cmd in capsys.readouterr().out


def test_pyproject_console_script():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert data["project"]["scripts"]["overlook"] == "cli.main:main"
    assert "cli" in data["tool"]["setuptools"]["packages"]


def test_default_api_url_matches_service_port(monkeypatch):
    from cli.main import DEFAULT_API_URL, _default_api_url

    assert DEFAULT_API_URL == "http://127.0.0.1:8085"
    monkeypatch.delenv("OVERLOOK_API_URL", raising=False)
    monkeypatch.delenv("SAMARITAN_API_URL", raising=False)
    assert _default_api_url() == DEFAULT_API_URL
    monkeypatch.setenv("OVERLOOK_API_URL", "http://example.test:9999")
    assert _default_api_url() == "http://example.test:9999"


def test_module_entrypoint_subprocess(fx_root):
    env = {**os.environ, "OVERLOOK_ROOT": str(fx_root)}
    proc = subprocess.run(
        [sys.executable, "-m", "cli", "--offline", "stats", "--json"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["catalog"]["cameras_total"] == 5


def test_build_gpu_plan_shape():
    plan = build_gpu_plan(account="acct", gpu="T4", cams=["a", "b"], max_frames=2)
    assert plan["dry_run"] is True and plan["confirm"] is False
    assert plan["estimated_frames"] == 4
    assert plan["cost"]["rate_cu_per_hour"] is None
    assert "0 CU" in plan["passive_burn_until_confirm"]


# --------------------------------------------------------------------- cameras


def test_cameras_list_offline_table(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "list", "--city", "Tokyo", "--limit", "1"])
    assert code == 0
    lines = out.strip().splitlines()
    assert lines[0].startswith("ID")
    assert set(lines[1]) <= {"-", " "} and "-" in lines[1]
    assert "tokyo-cross" in out or "tokyo-side" in out
    assert "1 of 2 cameras" in out


def test_cameras_list_offline_json_and_filters(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "list", "--city", "tokyo", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["source"] == "offline-catalog" and payload["total"] == 2
    assert {c["id"] for c in payload["cameras"]} == {"tokyo-cross", "tokyo-side"}

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "--country", "FI", "--json"])
    payload = json.loads(out)
    assert payload["total"] == 2
    assert all(c["origin"] == "global_catalog" for c in payload["cameras"])

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "query", "--country", "Japan", "--type", "youtube_hls", "--json"])
    payload = json.loads(out)
    assert payload["total"] == 2

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "--type", "caltrans_hls", "--json"])
    payload = json.loads(out)
    assert [c["id"] for c in payload["cameras"]] == ["ca-freeway"]

    code, out, _ = run_cli(capsys, fx_root, ["cameras", "--origin", "config", "--json"])
    payload = json.loads(out)
    assert payload["total"] == 3 and payload["source"] == "offline-catalog"


def test_camera_show_offline_and_shorthand(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "show", "tokyo-cross", "--json"])
    assert code == 0
    cam = json.loads(out)
    assert cam["city"] == "Tokyo" and cam["country"] == "JP"
    assert cam["source_kind"] == "youtube_hls" and cam["resolution"] == "1920x1080"
    assert cam["online"] is True

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "tokyo-cross"])
    assert code == 0 and "Tokyo Crossing" in out


def test_camera_show_unknown_is_exit_4_json(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "show", "nope", "--json"])
    assert code == 4
    payload = json.loads(out)
    assert payload["code"] == 4 and "unknown camera" in payload["error"]


def test_camera_timeline_offline(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "cameras", "timeline", "tokyo-cross", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["count"] == 2
    assert payload["tracks"][0]["class_name"] == "person"


def test_cameras_add_rtsp_posts_to_service(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(
        capsys,
        fx_root,
        ["cameras", "add-rtsp", "--name", "Gate", "--url", "rtsp://admin:secret@192.168.1.20:554/s1", "--lat", "33.79", "--lon", "-117.89", "--json"],
        factory=factory_for(fake),
    )
    assert code == 0
    payload = json.loads(out)
    assert payload["id"] == "byo-abc123" and payload["status"] == "pending"
    path, body = fake.post_calls[0]
    assert path == "/api/byo"
    assert body["name"] == "Gate"
    assert body["url"].startswith("rtsp://")
    assert body["lat"] == 33.79 and body["lon"] == -117.89


def test_cameras_add_rtsp_requires_url_and_coords(capsys, fx_root):
    code, _, err = run_cli(capsys, fx_root, ["cameras", "add-rtsp", "--lat", "1", "--lon", "2"])
    assert code == 2
    assert "requires --url" in err

    code, _, err = run_cli(capsys, fx_root, ["cameras", "add-rtsp", "--url", "rtsp://h/s"])
    assert code == 2
    assert "requires --lat and --lon" in err


def test_cameras_add_rtsp_needs_service(capsys, fx_root):
    fake = FakeApiClient(up=False)
    code, out, _ = run_cli(
        capsys,
        fx_root,
        ["cameras", "add-rtsp", "--url", "rtsp://h/s", "--lat", "1", "--lon", "2", "--json"],
        factory=factory_for(fake),
    )
    assert code == 3
    assert fake.post_calls == []


def test_cameras_list_api_mode_enriches_country(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["cameras", "list", "--json"], factory=factory_for(fake))
    assert code == 0
    payload = json.loads(out)
    assert payload["source"] == "api" and payload["service"] == "up"
    assert payload["cameras"][0]["country"] == "JP"


def test_service_down_falls_back_to_catalog(capsys, fx_root):
    fake = FakeApiClient(up=False)
    code, out, err = run_cli(capsys, fx_root, ["cameras", "list", "--limit", "1", "--json"], factory=factory_for(fake))
    assert code == 0
    assert "offline catalog" in err
    payload = json.loads(out)
    assert payload["source"] == "offline-catalog" and payload["service"] == "down"


def test_require_api_service_down_is_exit_3(capsys, fx_root):
    fake = FakeApiClient(up=False)
    code, out, _ = run_cli(capsys, fx_root, ["--require-api", "cameras", "list", "--json"], factory=factory_for(fake))
    assert code == 3
    assert json.loads(out)["code"] == 3


# -------------------------------------------------------------------- clusters


def test_clusters_list_and_show_offline(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "clusters", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["count"] == 3
    assert {c["id"] for c in payload["clusters"]} == {"shinjuku-mini", "santa-ana-mini", "finland-mini"}

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "clusters", "show", "shinjuku-mini", "--json"])
    payload = json.loads(out)
    assert payload["camera_count"] == 2
    assert {c["id"] for c in payload["cameras"]} == {"tokyo-cross", "tokyo-side"}

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "clusters", "finland-mini"])
    assert code == 0 and "Helsinki" in out

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "clusters", "show", "nope", "--json"])
    assert code == 4


# ---------------------------------------------------------------------- search


def test_search_offline_text_ranking(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "search", "red", "person", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["results"][0]["track_id"] == "tokyo-cross:1"
    assert payload["results"][0]["score"] >= payload["results"][-1]["score"]
    assert "embedding" not in payload["results"][0]

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "search", "red", "person"])
    assert code == 0 and "SCORE" in out and "tokyo-cross:1" in out


def test_search_offline_live_mode_is_honest(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "search", "person", "--mode", "live", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["results"] == [] and "service" in payload["note"]


def test_search_events_offline(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "search", "--events", "person", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["mode"] == "events"
    assert payload["results"] and all(r["class_name"] == "person" for r in payload["results"])


def test_search_api_mode_passes_query(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["search", "person", "with", "backpack", "--cluster", "shinjuku-mini", "--json"], factory=factory_for(fake))
    assert code == 0
    payload = json.loads(out)
    assert payload["source"] == "api"
    assert payload["results"][0]["track_id"] == "api-track:1"
    search_call = [c for c in fake.get_calls if c[0] == "/api/search"][0]
    assert search_call[1]["q"] == "person with backpack"
    assert search_call[1]["cluster"] == "shinjuku-mini"


# -------------------------------------------------------------------- snapshot


def test_snapshot_offline_radar(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "snapshot", "--cluster", "shinjuku-mini", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["mode"] == "replay-offline"
    assert payload["stats"]["persons"] == 1 and payload["stats"]["vehicles"] == 1
    assert payload["count"] == 2

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "snapshot"])
    assert code == 0 and "persons" in out and "TRACK" in out


def test_snapshot_camera_offline_saves_bytes(capsys, fx_root, tmp_path):
    out_path = tmp_path / "frame.jpg"
    code, out, _ = run_cli(
        capsys, fx_root, ["--offline", "snapshot", "camera", "tokyo-cross", "--out", str(out_path), "--json"]
    )
    assert code == 0
    assert out_path.read_bytes() == b"\xff\xd8\xff\xe0fixture-still"
    assert json.loads(out)["saved_to"] == str(out_path)


def test_snapshot_camera_api_bytes(capsys, fx_root, tmp_path):
    fake = FakeApiClient(up=True)
    out_path = tmp_path / "api-frame.jpg"
    code, out, _ = run_cli(capsys, fx_root, ["snapshot", "--camera", "api-tokyo", "--out", str(out_path)], factory=factory_for(fake))
    assert code == 0
    assert out_path.read_bytes() == b"\xff\xd8\xff\xe0fake-jpeg"
    assert "api-tokyo" in out


# --------------------------------------------------------------- detect / track


def test_detect_api_reads_telemetry(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["detect", "api-tokyo", "--json"], factory=factory_for(fake))
    assert code == 0
    payload = json.loads(out)
    assert payload["source"] == "api"
    assert payload["count"] == 1
    assert payload["detections"][0]["track_id"] == "api-tokyo:1"
    assert payload["telemetry"]["frame_source"] == "live"
    assert any(call[0] == "/api/cameras/api-tokyo/telemetry" for call in fake.get_calls)


def test_detect_offline_degrades_to_archive(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "detect", "tokyo-cross", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["source"] == "offline-catalog"
    assert payload["count"] == 2
    assert all(d["source"] == "archive" for d in payload["detections"])
    assert "archive detections" in payload["note"]

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "detect", "tokyo-cross"])
    assert code == 0 and "person" in out and "No detections" not in out


def test_detect_unknown_offline_is_exit_4(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "detect", "nope", "--json"])
    assert code == 4
    assert json.loads(out)["code"] == 4


def test_track_api_and_offline(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["track", "api-track:1", "--json"], factory=factory_for(fake))
    assert code == 0
    payload = json.loads(out)
    assert payload["camera_name"] == "API Tokyo"
    assert payload["path"][0]["camera_id"] == "api-tokyo"

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "track", "tokyo-cross:1", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["class_name"] == "person" and payload["source"] == "offline-catalog"

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "track", "tokyo-cross:1"])
    assert code == 0 and "tokyo-cross" in out and "person" in out

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "track", "nope:9", "--json"])
    assert code == 4
    assert json.loads(out)["code"] == 4


# ------------------------------------------------------------------ tripwires


def test_tripwires_list_api(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["tripwires", "list", "--json"], factory=factory_for(fake))
    assert code == 0
    payload = json.loads(out)
    assert payload["count"] == 2 and payload["armed"] == 1
    assert {r["id"] for r in payload["rules"]} == {"crowd-surge", "gate-watch"}

    code, out, _ = run_cli(capsys, fx_root, ["tripwires"], factory=factory_for(fake))
    assert code == 0 and "Crowd surge" in out and "1 of 2 armed" in out


def test_tripwires_add_and_delete(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(
        capsys,
        fx_root,
        ["tripwires", "add", "--name", "Gate watch", "--type", "dwell", "--threshold", "20", "--class", "person", "--camera", "api-tokyo", "--cooldown", "45", "--json"],
        factory=factory_for(fake),
    )
    assert code == 0
    assert json.loads(out)["id"] == "cli-rule"
    path, body = fake.post_calls[0]
    assert path == "/api/alerts"
    assert body == {
        "name": "Gate watch", "type": "dwell", "threshold": 20,
        "class_name": "person", "camera_id": "api-tokyo", "query": None, "cooldown_s": 45,
    }

    code, out, _ = run_cli(capsys, fx_root, ["tripwires", "delete", "crowd-surge", "--json"], factory=factory_for(fake))
    assert code == 0
    assert json.loads(out)["deleted"] == "crowd-surge"
    assert fake.delete_calls[-1] == ("/api/alerts/crowd-surge",)

    code, out, _ = run_cli(capsys, fx_root, ["tripwires", "crowd-surge", "--json"], factory=factory_for(fake))
    assert code == 0
    assert fake.delete_calls[-1] == ("/api/alerts/crowd-surge",)


def test_tripwires_add_query_requires_query(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, _, err = run_cli(capsys, fx_root, ["tripwires", "add", "--type", "query_match"], factory=factory_for(fake))
    assert code == 2
    assert "--query" in err
    assert fake.post_calls == []


def test_tripwires_needs_service(capsys, fx_root):
    fake = FakeApiClient(up=False)
    code, out, _ = run_cli(capsys, fx_root, ["tripwires", "list", "--json"], factory=factory_for(fake))
    assert code == 3
    assert json.loads(out)["code"] == 3


# ---------------------------------------------------------------------- events


def test_events_list_offline_light_rows(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "events", "list", "--provenance", "real", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["count"] == 1
    event = payload["events"][0]
    assert event["id"] == 1 and event["siglip_len"] == 2
    assert "siglip_vec" not in event and "pose" not in event


def test_events_show_offline_by_id_and_composite(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "events", "show", "1", "--json"])
    assert code == 0
    event = json.loads(out)
    assert event["siglip_vec"] == [1.0, 0.0] and event["bbox"] == [0, 0, 10, 20]

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "events", "tokyo-cross:1", "--json"])
    assert code == 0 and json.loads(out)["id"] == 1

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "events", "show", "999", "--json"])
    assert code == 4


def test_events_list_api_strips_vectors(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["events", "list", "--json"], factory=factory_for(fake))
    assert code == 0
    event = json.loads(out)["events"][0]
    assert event["siglip_vec_len"] == 3 and "siglip_vec" not in event


def test_events_alerts_api_and_offline_refusal(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["events", "alerts", "--json"], factory=factory_for(fake))
    assert code == 0
    assert json.loads(out)["events"][0]["id"] == "a1"

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "events", "alerts", "--json"])
    assert code == 3
    assert "in memory" in json.loads(out)["error"]


# ----------------------------------------------------------------------- watch


def test_watch_events_bounded_offline_json_lines(capsys, fx_root):
    code, out, _ = run_cli(
        capsys, fx_root, ["--offline", "watch", "--json", "--max-polls", "2", "--interval", "0", "--limit", "2"]
    )
    assert code == 0
    lines = [json.loads(line) for line in out.strip().splitlines() if line.strip()]
    assert [e["id"] for e in lines] == [3, 2]  # first poll only; second poll has nothing new


def test_watch_tracks_offline_human(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "watch", "--tracks", "--max-polls", "1", "--interval", "0", "--limit", "1"])
    assert code == 0
    assert "person" in out and "tokyo-cross" in out


def test_watch_alerts_offline_is_exit_3(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "watch", "--alerts", "--max-polls", "1", "--json"])
    assert code == 3
    assert json.loads(out)["code"] == 3


# ----------------------------------------------------------------------- stats


def test_stats_offline_json_and_table(capsys, fx_root):
    code, out, _ = run_cli(capsys, fx_root, ["--offline", "stats", "--json"])
    assert code == 0
    payload = json.loads(out)
    assert payload["catalog"]["cameras_config"] == 3
    assert payload["catalog"]["cameras_global"] == 2
    assert payload["catalog"]["cameras_total"] == 5
    assert payload["track_events"]["total"] == 3
    assert payload["track_events"]["by_provenance"]["real"] == 1
    assert payload["replay"]["tracks"] == 3

    code, out, _ = run_cli(capsys, fx_root, ["--offline", "stats"])
    assert code == 0 and "by_country" in out and "track events" in out


def test_stats_require_api_down_is_exit_3(capsys, fx_root):
    fake = FakeApiClient(up=False)
    code, out, _ = run_cli(capsys, fx_root, ["--require-api", "stats", "--json"], factory=factory_for(fake))
    assert code == 3


def test_health_api_up_and_down(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["health", "--json"], factory=factory_for(fake))
    assert code == 0 and json.loads(out)["ok"] is True

    fake_down = FakeApiClient(up=False)
    code, out, _ = run_cli(capsys, fx_root, ["health", "--json"], factory=factory_for(fake_down))
    assert code == 3
    payload = json.loads(out)
    assert payload["ok"] is False and payload["service"] == "down"
    assert payload["catalog"]["cameras_total"] == 5


# ------------------------------------------------------------------- gpu-batch


def test_gpu_batch_no_confirm_refuses_and_never_posts(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, err = run_cli(capsys, fx_root, ["gpu-batch", "--account", "acct"], factory=factory_for(fake))
    assert code == 5
    assert "refused" in err
    assert fake.post_calls == []
    assert "dry-run" in out


def test_gpu_batch_no_confirm_json_plan(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["gpu-batch", "--json", "--account", "acct", "--gpu", "T4", "--cams", "tokyo-cross,ca-freeway"], factory=factory_for(fake))
    assert code == 5
    plan = json.loads(out)
    assert plan["dry_run"] is True and plan["confirm"] is False
    assert plan["gpu_requested"] == "T4"
    assert plan["cams"] == ["tokyo-cross", "ca-freeway"]
    assert plan["estimated_frames"] == 6
    assert plan["cost"]["rate_cu_per_hour"] is None
    assert fake.post_calls == []


def test_gpu_batch_dry_run_explicit_exit_0(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["gpu-batch", "--dry-run", "--json"], factory=factory_for(fake))
    assert code == 0
    assert json.loads(out)["dry_run"] is True
    assert fake.post_calls == []


def test_gpu_batch_confirm_posts_once(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(
        capsys,
        fx_root,
        ["gpu-batch", "--confirm", "--account", "acct", "--gpu", "T4", "--cams", "tokyo-cross", "--max-frames", "2", "--skip-qwen", "--json"],
        factory=factory_for(fake),
    )
    assert code == 0
    payload = json.loads(out)
    assert payload["run_id"] == "run123" and payload["dry_run"] is False
    assert len(fake.post_calls) == 1
    path, body = fake.post_calls[0]
    assert path == "/api/gpu/run-batch"
    assert body == {"confirm": True, "account": "acct", "gpu": "T4", "cams": ["tokyo-cross"], "max_frames": 2, "skip_qwen": True}


def test_gpu_batch_confirm_service_down_never_posts(capsys, fx_root):
    fake = FakeApiClient(up=False)
    code, out, _ = run_cli(capsys, fx_root, ["gpu-batch", "--confirm", "--json"], factory=factory_for(fake))
    assert code == 3
    assert fake.post_calls == []
    assert json.loads(out)["code"] == 3


def test_gpu_batch_status(capsys, fx_root):
    fake = FakeApiClient(up=True)
    code, out, _ = run_cli(capsys, fx_root, ["gpu-batch", "status", "--json"], factory=factory_for(fake))
    assert code == 0
    payload = json.loads(out)
    assert payload["running"] is False
    assert "status" not in json.dumps(payload.get("last_result"))
