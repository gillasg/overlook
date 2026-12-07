"""NYC DOT 1 fps JPEG poller with frame-hash deduplication.

``webcams.nyctmc.org`` is keyless and returns a 352x240 JPEG per camera. The server
updates roughly once per second, but the exact cadence jitters; we poll, hash, and only
emit frames whose bytes actually changed.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field

import httpx
import numpy as np

from .health import StreamStatus

UA = "Mozilla/5.0 (X11; Linux x86_64) Overlook/0.2 (+https://webcams.nyctmc.org)"


@dataclass
class DotFrame:
    camera_id: str
    jpeg: bytes
    sha256: str
    fetched_at: float
    changed: bool
    last_modified: str | None = None
    width: int = 352
    height: int = 240
    meta: dict = field(default_factory=dict)

    def to_bgr(self) -> np.ndarray:
        import cv2

        img = cv2.imdecode(np.frombuffer(self.jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError("JPEG decode failed")
        return img


class NYCDotPoller:
    """One DOT camera. Tracks the last content hash to suppress duplicate frames."""

    def __init__(
        self,
        camera: dict,
        *,
        poll_interval_s: float = 1.0,
        timeout: float = 15.0,
        status: StreamStatus | None = None,
    ):
        self.camera = camera
        self.camera_id = camera["id"]
        self.url = camera["source"]["image_url"]
        self.poll_interval_s = poll_interval_s
        self.status = status or StreamStatus(camera_id=self.camera_id, kind="nyc_dot_jpeg")
        self.status.source_url = self.url
        self.client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": UA, "Accept": "image/jpeg,*/*"},
            follow_redirects=True,
        )
        self.last_hash: str | None = None
        self.stop_requested = False

    def fetch(self) -> DotFrame:
        started = time.time()
        r = self.client.get(self.url)
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "image" not in ctype:
            raise RuntimeError(f"unexpected content-type {ctype!r}")
        data = r.content
        if len(data) < 1500:
            raise RuntimeError(f"short JPEG ({len(data)} bytes)")
        digest = hashlib.sha256(data).hexdigest()
        changed = digest != self.last_hash
        self.last_hash = digest
        self.status.mark_ok((time.time() - started) * 1000, frames=1 if changed else 0)
        self.status.extra["last_modified"] = r.headers.get("last-modified")
        return DotFrame(
            camera_id=self.camera_id,
            jpeg=data,
            sha256=digest,
            fetched_at=time.time(),
            changed=changed,
            last_modified=r.headers.get("last-modified"),
            meta={"bytes": len(data), "latency_ms": round((time.time() - started) * 1000, 1)},
        )

    def iter_changed(self) -> "NYCDotPoller":
        while not self.stop_requested:
            try:
                frame = self.fetch()
                if frame.changed:
                    yield frame
            except Exception as exc:  # noqa: BLE001
                self.status.mark_error(str(exc))
            time.sleep(self.poll_interval_s)

    def close(self) -> None:
        self.client.close()


def dot_inventory(timeout: float = 30.0) -> list[dict]:
    """Fetch the public camera inventory (994 cameras, keyless)."""
    with httpx.Client(timeout=timeout, headers={"User-Agent": UA}) as client:
        r = client.get("https://webcams.nyctmc.org/api/cameras")
        r.raise_for_status()
        return r.json()
