"""Feed registry helpers shared by ingestion, pipeline and server."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Iterable

from envutil import env

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "clusters.json"
SAMPLES_DIR = ROOT / "data" / "samples"
LIVE_DIR = ROOT / "data" / "live"
TRACKS_PATH = ROOT / "data" / "tracks" / "replay.jsonl"
STATUS_PATH = ROOT / "data" / "status.json"

DEFAULT_PROXY = "socks5h://127.0.0.1:1081"


def load_config(path: Path | str | None = None) -> dict:
    return json.loads(Path(path or CONFIG_PATH).read_text())


def clusters(config: dict | None = None) -> dict:
    return (config or load_config())["clusters"]


def get_cluster(name: str, config: dict | None = None) -> dict:
    cs = clusters(config)
    if name not in cs:
        raise KeyError(f"unknown cluster {name!r}; available: {', '.join(cs)}")
    return cs[name]


def iter_cameras(cluster: str | None = None, config: dict | None = None) -> Iterable[dict]:
    cs = clusters(config)
    names = [cluster] if cluster and cluster != "all" else list(cs)
    for name in names:
        for cam in cs[name]["cameras"]:
            yield {**cam, "cluster": name}


def camera_by_id(camera_id: str, config: dict | None = None) -> dict:
    for cam in iter_cameras(None, config):
        if cam["id"] == camera_id:
            return cam
    raise KeyError(camera_id)


def proxy_url() -> str:
    return env("SOCKS_PROXY", DEFAULT_PROXY) or DEFAULT_PROXY


def ytdlp_command() -> list[str]:
    """Prefer the venv module, then a binary on PATH, then the legacy workspace copy."""
    configured = env("YTDLP")
    if configured:
        return [configured]
    venv_bin = Path(sys.executable).parent / "yt-dlp"
    if venv_bin.exists():
        return [str(venv_bin)]
    found = shutil.which("yt-dlp")
    if found:
        return [found]
    return [sys.executable, "-m", "yt_dlp"]


def ensure_dirs() -> None:
    for p in (SAMPLES_DIR, LIVE_DIR, TRACKS_PATH.parent):
        p.mkdir(parents=True, exist_ok=True)
