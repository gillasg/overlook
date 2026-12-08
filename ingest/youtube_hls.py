"""YouTube 1080p30 live HLS puller with proxy egress and auto-reconnect.

Design notes
------------
* YouTube is only reachable from a residential IP. Every yt-dlp and HTTP call in this
  module goes through ``OVERLOOK_SOCKS_PROXY`` (default ``socks5h://127.0.0.1:1081``).
* We fetch one 5 s segment at a time into ``data/live/``, decode it, and delete it. No
  recording, no archive, no re-broadcast.
* Manifests expire; on any failure the manifest is re-resolved with capped backoff.

The segment reader itself is shared with the public DOT HLS adapters in
``ingest/hls.py`` so the read-and-discard policy has exactly one implementation.
"""

from __future__ import annotations

import concurrent.futures
import json

from envutil import env

from . import hls
from .hls import (  # re-exported for the pipeline and the existing test suite
    EXTINF_RE,
    SEQ_RE,
    FrameBatch,
    GenericHLSStream,
    HLSClient,
    StillFrame,
    extract_frames,
    parse_manifest,
    run_command,
)
from .sources import proxy_url, ytdlp_command

__all__ = [
    "EXTINF_RE",
    "SEQ_RE",
    "FrameBatch",
    "StillFrame",
    "HLSClient",
    "YouTubeHLSStream",
    "extract_frames",
    "parse_manifest",
    "probe_streams",
    "resolve_manifest",
]


def _run(cmd: list[str], timeout: float = 120):
    return run_command(cmd, timeout=timeout)


def resolve_manifest(video_id: str, proxy: str | None = None, timeout: float = 90) -> str:
    """Ask yt-dlp for a live HLS manifest URL, through the residential proxy."""
    proxy = proxy or proxy_url()
    cmd = ytdlp_command() + [
        "--no-warnings",
        "-g",
        "-f",
        "bestvideo[height<=1080]/best[height<=1080]/best",
        "--proxy",
        proxy,
        "--socket-timeout",
        "25",
    ]
    cookies = env("YTDLP_COOKIES")
    if cookies:
        cmd += ["--cookies", cookies]
    extractor_args = env("YTDLP_EXTRACTOR_ARGS")
    if extractor_args:
        cmd += ["--extractor-args", extractor_args]
    cmd.append(f"https://www.youtube.com/watch?v={video_id}")
    proc = _run(cmd, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"yt-dlp failed for {video_id}: {proc.stderr.strip()[-300:]}")
    urls = [u.strip() for u in proc.stdout.splitlines() if ".m3u8" in u]
    if not urls:
        raise RuntimeError(f"yt-dlp returned no HLS manifest for {video_id}")
    return urls[0]


class YouTubeHLSStream(GenericHLSStream):
    """One live YouTube camera. Always egresses through the residential proxy."""

    def __init__(
        self,
        camera: dict,
        *,
        proxy: str | None = None,
        fps: float = 2.0,
        width: int | None = 960,
        status=None,
    ):
        self.video_id = camera["source"]["video_id"]
        super().__init__(
            camera,
            proxy=proxy or proxy_url(),
            fps=fps,
            width=width,
            status=status,
        )

    def resolve_manifest(self) -> str:
        return resolve_manifest(self.video_id, self.proxy)


def probe_streams(cameras: list[dict], max_workers: int = 4) -> dict[str, dict]:
    """Metadata probe for a handful of YouTube cameras (``capture_samples --probe``)."""

    def probe(cam: dict) -> tuple[str, dict]:
        cmd = ytdlp_command() + [
            "--no-warnings",
            "-J",
            "--proxy",
            proxy_url(),
            "--socket-timeout",
            "25",
            f"https://www.youtube.com/watch?v={cam['source']['video_id']}",
        ]
        try:
            proc = _run(cmd, timeout=120)
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip()[-200:])
            data = json.loads(proc.stdout)
            vf = [
                f
                for f in data.get("formats", [])
                if f.get("vcodec") not in (None, "none") and f.get("height")
            ]
            vf.sort(key=lambda f: (f.get("height") or 0, f.get("fps") or 0))
            best = vf[-1] if vf else {}
            return cam["id"], {
                "live": data.get("is_live"),
                "width": best.get("width"),
                "height": best.get("height"),
                "fps": best.get("fps"),
                "codec": best.get("vcodec"),
                "tbr_kbps": round(best.get("tbr") or 0),
                "channel": data.get("channel"),
                "title": data.get("title"),
            }
        except Exception as exc:  # noqa: BLE001
            return cam["id"], {"error": str(exc)[-240:]}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        return dict(pool.map(probe, cameras))


# Keep ``hls`` importable for callers that monkeypatch the shared reader.
_ = hls
