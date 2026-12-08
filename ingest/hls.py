"""Shared HLS segment reader for every live video source.

Overlook never keeps a stream open and never records. It resolves a manifest, downloads
one short segment into ``data/live/``, decodes it, and deletes it. YouTube uses the same
reader through the residential proxy; Caltrans and other public HLS feeds are read
direct/keyless.

``parse_manifest`` and ``extract_frames`` live here so the source adapters stay tiny and
the read-and-discard policy is enforced in one place.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

import cv2
import httpx
import numpy as np

from .health import StreamStatus
from .sources import LIVE_DIR, proxy_url

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

EXTINF_RE = re.compile(r"#EXTINF:([0-9.]+),")
SEQ_RE = re.compile(r"#EXT-X-MEDIA-SEQUENCE:(\d+)")


@dataclass
class FrameBatch:
    camera_id: str
    frames: list[np.ndarray]
    segment_seq: int
    segment_duration_s: float
    fetched_at: float
    manifest_url: str
    segment_url: str
    decode_ms: float
    meta: dict = field(default_factory=dict)

    @property
    def width(self) -> int:
        return int(self.frames[0].shape[1]) if self.frames else 0

    @property
    def height(self) -> int:
        return int(self.frames[0].shape[0]) if self.frames else 0


@dataclass
class StillFrame:
    camera_id: str
    frame: np.ndarray
    fetched_at: float
    manifest_url: str
    segment_url: str
    segment_seq: int
    meta: dict = field(default_factory=dict)


def run_command(cmd: list[str], timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def parse_manifest(text: str, manifest_url: str) -> tuple[int, float, list[str]]:
    """Return ``(media_sequence, last_segment_duration, segment_urls)``."""
    seq_match = SEQ_RE.search(text)
    seq = int(seq_match.group(1)) if seq_match else 0
    segments: list[str] = []
    durations: list[float] = []
    last_duration = 5.0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            m = EXTINF_RE.match(line)
            if m:
                last_duration = float(m.group(1))
            continue
        if line.startswith("#"):
            continue
        segments.append(urljoin(manifest_url, line))
        durations.append(last_duration)
    if not segments:
        raise RuntimeError("HLS manifest has no segments")
    return seq, durations[-1] if durations else 5.0, segments


def first_variant_url(text: str, manifest_url: str) -> str | None:
    """Return the first variant playlist in a master playlist, if this is one."""
    if "#EXT-X-STREAM-INF" not in text:
        return None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        return urljoin(manifest_url, line)
    return None


class HLSClient:
    """Small httpx client. ``proxy=None`` means direct/keyless egress."""

    def __init__(self, proxy: str | None = None, timeout: float = 40.0, extra_headers: dict | None = None):
        headers = {"User-Agent": UA, "Accept": "*/*"}
        if extra_headers:
            headers.update(extra_headers)
        kwargs: dict = {
            "timeout": httpx.Timeout(timeout, connect=20.0),
            "headers": headers,
            "follow_redirects": True,
        }
        if proxy:
            kwargs["proxy"] = proxy
        self.proxy = proxy
        self._client = httpx.Client(**kwargs)

    def get_text(self, url: str) -> str:
        r = self._client.get(url)
        r.raise_for_status()
        return r.text

    def get_bytes(self, url: str) -> bytes:
        r = self._client.get(url)
        r.raise_for_status()
        return r.content

    def close(self) -> None:
        self._client.close()


def _ffmpeg_extract(
    segment_path: Path, out_dir: Path, fps: float, width: int | None, quality: int = 3
) -> list[np.ndarray]:
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(segment_path)]
    vf = f"fps={fps}"
    if width:
        vf += f",scale={width}:-2"
    cmd += ["-vf", vf, "-q:v", str(quality), str(out_dir / "f_%04d.jpg")]
    proc = run_command(cmd, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg decode failed: {proc.stderr.strip()[-300:]}")
    frames = []
    for p in sorted(out_dir.glob("f_*.jpg")):
        img = cv2.imread(str(p))
        if img is not None:
            frames.append(img)
    return frames


def extract_frames(
    segment_bytes: bytes,
    *,
    fps: float = 2.0,
    width: int | None = 960,
    max_frames: int | None = None,
    quality: int = 3,
) -> list[np.ndarray]:
    """Decode a .ts segment into BGR frames, then delete the temporary files."""
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="seg_", dir=LIVE_DIR))
    try:
        seg_path = tmp / "segment.ts"
        seg_path.write_bytes(segment_bytes)
        frames = _ffmpeg_extract(seg_path, tmp, fps, width, quality)
        if max_frames is not None:
            frames = frames[:max_frames]
        return frames
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class GenericHLSStream:
    """One live HLS camera. ``iter_batches`` is a restartable generator.

    ``resolve`` overrides how the manifest URL is discovered. It defaults to the
    camera's ``source.stream_url`` field, which is what public DOT feeds publish.
    YouTube subclasses this and resolves through yt-dlp + the residential proxy.
    """

    def __init__(
        self,
        camera: dict,
        *,
        proxy: str | None = None,
        fps: float = 2.0,
        width: int | None = 960,
        status: StreamStatus | None = None,
        extra_headers: dict | None = None,
    ):
        self.camera = camera
        self.camera_id = camera["id"]
        self.proxy = proxy
        self.fps = fps
        self.width = width
        self.status = status or StreamStatus(camera_id=self.camera_id, kind="hls")
        self.status.source_url = camera.get("source", {}).get("stream_url")
        self.client = HLSClient(proxy, extra_headers=extra_headers)
        self._manifest_url: str | None = None
        self._manifest_at: float = 0.0
        self._last_seq: int = -1
        self._manifest_ttl_s = 15 * 60
        self.stop_requested = False

    # -------------------------------------------------------------- manifest
    def resolve_manifest(self) -> str:
        url = self.camera.get("source", {}).get("stream_url")
        if not url:
            raise RuntimeError(f"camera {self.camera_id} has no stream_url")
        return url

    def manifest(self, force: bool = False) -> str:
        fresh = self._manifest_url and time.time() - self._manifest_at < self._manifest_ttl_s
        if fresh and not force:
            return self._manifest_url  # type: ignore[return-value]
        self._manifest_url = self.resolve_manifest()
        self._manifest_at = time.time()
        self.status.source_url = self._manifest_url
        return self._manifest_url

    # -------------------------------------------------------------- segments
    def _fetch_segment(self) -> tuple[str, int, float, bytes]:
        manifest_url = self.manifest()
        text = self.client.get_text(manifest_url)
        # Public DOT feeds usually publish a master playlist that points at a variant
        # chunklist; YouTube publishes the segment list directly. Follow up to three
        # variant levels before reading segments.
        for _ in range(3):
            variant = first_variant_url(text, manifest_url)
            if not variant:
                break
            manifest_url = variant
            text = self.client.get_text(manifest_url)
        seq, duration, segments = parse_manifest(text, manifest_url)
        # The final segment can still be growing; try it first, then the one before.
        order = [-1, -2] if len(segments) > 1 else [-1]
        errors: list[str] = []
        for idx in order:
            url = segments[idx]
            try:
                data = self.client.get_bytes(url)
                if len(data) < 2000:
                    raise RuntimeError(f"short segment ({len(data)} bytes)")
                return manifest_url, seq, duration, data
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
        raise RuntimeError("segment fetch failed: " + " | ".join(errors))

    def capture_still(self, quality: int = 2) -> StillFrame:
        started = time.time()
        manifest_url, seq, duration, data = self._fetch_segment()
        frames = extract_frames(data, fps=1.0, width=None, max_frames=1, quality=quality)
        if not frames:
            raise RuntimeError("no frame decoded")
        self.status.mark_ok((time.time() - started) * 1000, frames=1)
        return StillFrame(
            camera_id=self.camera_id,
            frame=frames[0],
            fetched_at=time.time(),
            manifest_url=manifest_url,
            segment_url="last",
            segment_seq=seq,
            meta={"segment_duration_s": duration, "bytes": len(data)},
        )

    def capture_frames(self, n: int = 4, fps: float = 2.0, width: int | None = 960) -> list[np.ndarray]:
        started = time.time()
        _, seq, duration, data = self._fetch_segment()
        frames = extract_frames(data, fps=fps, width=width, max_frames=n, quality=3)
        if not frames:
            raise RuntimeError("no frames decoded")
        self.status.mark_ok((time.time() - started) * 1000, frames=len(frames))
        return frames

    def iter_batches(self, max_idle_rounds: int = 0) -> "GenericHLSStream":
        """Yield FrameBatch objects until stopped. Reconnects on any error."""
        failures = 0
        idle = 0
        while not self.stop_requested:
            try:
                manifest_url, seq, duration, data = self._fetch_segment()
                if seq == self._last_seq:
                    idle += 1
                    if max_idle_rounds and idle > max_idle_rounds:
                        return
                    time.sleep(1.0)
                    continue
                idle = 0
                started = time.time()
                frames = extract_frames(data, fps=self.fps, width=self.width, quality=3)
                decode_ms = (time.time() - started) * 1000
                if not frames:
                    raise RuntimeError("segment decoded to zero frames")
                self._last_seq = seq
                failures = 0
                self.status.mark_ok(decode_ms, frames=len(frames))
                yield FrameBatch(
                    camera_id=self.camera_id,
                    frames=frames,
                    segment_seq=seq,
                    segment_duration_s=duration,
                    fetched_at=time.time(),
                    manifest_url=manifest_url,
                    segment_url="last",
                    decode_ms=decode_ms,
                    meta={"bytes": len(data)},
                )
            except Exception as exc:  # noqa: BLE001
                failures += 1
                self.status.mark_error(str(exc))
                if failures >= 2:
                    self.status.reconnects += 1
                    self._manifest_url = None
                time.sleep(min(30.0, 1.5 * 2 ** min(failures, 5)))

    def close(self) -> None:
        self.client.close()


def default_proxy() -> str | None:
    """YouTube always needs the residential proxy; direct feeds pass ``proxy=None``."""
    return proxy_url()
