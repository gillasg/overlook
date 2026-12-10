"""Camera frame resolution and annotation for the in-app live viewer.

The daemon never re-broadcasts a stream. It serves one JPEG at a time: the newest frame
retained by the live NYC DOT poller when that camera is genuinely live, otherwise the most
recent verified capture or track crop (clearly labelled ``ARCHIVE`` in the UI).
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ingest.sources import ROOT

SAMPLES_DIR = ROOT / "data" / "samples"
CROPS_DIR = ROOT / "data" / "crops"

LIVE_COLOR = (111, 230, 255)
ARCHIVE_COLOR = (255, 196, 107)
INK = (4, 7, 13)


@dataclass
class FrameSelection:
    data: bytes
    source: str
    path: Path | None
    index: int
    count: int
    age_s: float | None
    width: int
    height: int
    fetched_at: float | None = None


_DIM_CACHE: dict[tuple[str, float], tuple[int, int]] = {}


def jpeg_size(data: bytes) -> tuple[int, int]:
    try:
        with Image.open(io.BytesIO(data)) as img:
            return img.size
    except Exception:  # noqa: BLE001
        return (0, 0)


def ensure_jpeg(data: bytes) -> bytes:
    """Return JPEG bytes, converting operator PNG snapshots (a handful exist)."""
    if data.startswith(b"\xff\xd8"):
        return data
    try:
        with Image.open(io.BytesIO(data)) as img:
            out = io.BytesIO()
            img.convert("RGB").save(out, format="JPEG", quality=86, optimize=True)
            return out.getvalue()
    except Exception:  # noqa: BLE001
        return data


def _dims(path: Path) -> tuple[int, int]:
    stat = path.stat()
    key = (str(path), stat.st_mtime)
    cached = _DIM_CACHE.get(key)
    if cached:
        return cached
    try:
        with Image.open(path) as img:
            size = img.size
    except Exception:  # noqa: BLE001
        size = (0, 0)
    _DIM_CACHE[key] = size
    return size


def camera_sample_frames(camera_id: str) -> list[Path]:
    folder = SAMPLES_DIR / camera_id
    if not folder.is_dir():
        return []
    frames = sorted(folder.glob("frame_*.jpg"))
    still = folder / "still.jpg"
    if not frames and still.exists():
        frames = [still]
    return [p for p in frames if p.exists()]


def camera_crop_frames(camera_id: str, tracks: list[dict]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for tr in tracks:
        if tr.get("camera_id") != camera_id:
            continue
        crop = tr.get("crop")
        if not crop or crop in seen:
            continue
        path = ROOT / crop
        if path.exists():
            seen.add(crop)
            out.append(path)
    return out


def frame_candidates(camera_id: str, tracks: list[dict]) -> tuple[list[Path], str]:
    samples = camera_sample_frames(camera_id)
    if samples:
        return samples, "sample"
    crops = camera_crop_frames(camera_id, tracks)
    if crops:
        return crops, "crop"
    return [], "none"


def select_frame(
    camera_id: str,
    tracks: list[dict],
    *,
    live_frame: dict | None = None,
    index: int | None = None,
) -> FrameSelection | None:
    now = time.time()
    if live_frame and live_frame.get("jpeg"):
        fetched = float(live_frame.get("fetched_at") or now)
        return FrameSelection(
            data=live_frame["jpeg"],
            source="live",
            path=None,
            index=0,
            count=1,
            age_s=round(max(0.0, now - fetched), 1),
            width=int(live_frame.get("width") or 0),
            height=int(live_frame.get("height") or 0),
            fetched_at=fetched,
        )

    candidates, source = frame_candidates(camera_id, tracks)
    if not candidates:
        return None
    idx = index if index is not None else int(now * 1.5) % len(candidates)
    idx = max(0, min(idx, len(candidates) - 1))
    path = candidates[idx]
    try:
        data = path.read_bytes()
    except OSError:
        return None
    width, height = _dims(path)
    age = round(max(0.0, now - path.stat().st_mtime), 1)
    return FrameSelection(
        data=data,
        source=source,
        path=path,
        index=idx,
        count=len(candidates),
        age_s=age,
        width=width,
        height=height,
        fetched_at=path.stat().st_mtime,
    )


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0], box[3] - box[1]


def _pill(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font,
    *,
    fill: tuple[int, int, int],
    fg: tuple[int, int, int],
) -> tuple[int, int]:
    pad_x, pad_y = 8, 4
    w, h = _text_size(draw, text, font)
    x, y = xy
    draw.rounded_rectangle(
        (x, y, x + w + pad_x * 2, y + h + pad_y * 2),
        radius=4,
        fill=fill,
    )
    draw.text((x + pad_x, y + pad_y - 1), text, font=font, fill=fg)
    return w + pad_x * 2, h + pad_y * 2


def annotate_jpeg(
    data: bytes,
    *,
    camera_id: str,
    camera_name: str,
    badge: str,
    resolution: str,
    fps: float | None,
    latency_ms: float | None,
    age_s: float | None,
    detections: list[dict] | None = None,
) -> bytes:
    """Burn YOLO boxes, reticles, a source badge and telemetry onto one snapshot."""
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:  # noqa: BLE001
        return data

    draw = ImageDraw.Draw(img, "RGBA")
    base = max(12, min(30, img.width // 80))
    font = _font(base)
    small = _font(max(10, int(base * 0.78)))
    color = LIVE_COLOR if badge.upper() == "LIVE" else ARCHIVE_COLOR

    top = 10
    _pill(draw, (12, top), badge.upper(), font, fill=color, fg=INK)
    _pill(draw, (12 + 74, top), f"{camera_name}", small, fill=(6, 11, 19), fg=(219, 233, 244))

    telemetry = f"{resolution or 'unknown'}  {fps or '--'} FPS"
    tw, _ = _text_size(draw, telemetry, small)
    _pill(draw, (max(12, img.width - tw - 28), top), telemetry, small, fill=(6, 11, 19), fg=color)

    live_age = "live" if badge.upper() == "LIVE" else (f"{age_s:.0f}s cached" if age_s is not None else "replay")
    bottom = f"{live_age}  {latency_ms:.0f} ms" if latency_ms else live_age
    _pill(draw, (12, img.height - base - 28), bottom, small, fill=(6, 11, 19), fg=color)

    stamp = f"OVERLOOK · {camera_id}"
    sw, _ = _text_size(draw, stamp, small)
    _pill(
        draw,
        (max(12, img.width - sw - 28), img.height - base - 28),
        stamp,
        small,
        fill=(6, 11, 19),
        fg=(143, 182, 204),
    )

    for det in detections or []:
        bbox = det.get("bbox") or []
        if len(bbox) != 4:
            continue
        frame_size = det.get("frame_size") or [img.width, img.height]
        fw, fh = float(frame_size[0] or img.width), float(frame_size[1] or img.height)
        sx, sy = img.width / max(fw, 1), img.height / max(fh, 1)
        x1, y1, x2, y2 = (float(v) for v in bbox)
        x1, x2 = sorted((x1 * sx, x2 * sx))
        y1, y2 = sorted((y1 * sy, y2 * sy))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        det_color = LIVE_COLOR if det.get("source") == "live" else ARCHIVE_COLOR
        draw.rectangle((x1, y1, x2, y2), outline=(*det_color, 220), width=2)
        arm = max(5, min(14, (x2 - x1) / 5))
        for cx, cy in ((x1, y1), (x2, y1), (x1, y2), (x2, y2)):
            draw.line((cx, cy, cx + (arm if cx == x1 else -arm), cy), fill=(*det_color, 255), width=2)
            draw.line((cx, cy, cx, cy + (arm if cy == y1 else -arm)), fill=(*det_color, 255), width=2)
        mid_y = (y1 + y2) / 2
        draw.line((x1, mid_y, x1 - 6, mid_y), fill=(*det_color, 160), width=1)
        label = f"{det.get('class_name', 'object')} #{det.get('track_id', '?')}"
        conf = det.get("confidence")
        if conf is not None:
            label += f" {float(conf) * 100:.0f}%"
        lw, lh = _text_size(draw, label, small)
        ly = max(0, y1 - lh - 7)
        draw.rectangle((x1, ly, x1 + lw + 8, ly + lh + 6), fill=(4, 7, 13, 215))
        draw.text((x1 + 4, ly + 2), label, font=small, fill=det_color)

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=84, optimize=True)
    return out.getvalue()
