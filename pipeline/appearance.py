"""Pluggable appearance descriptors for cross-camera re-identification.

Three backends share one tiny interface:

* ``OSNetEmbedder`` — the vendored OSNet-AIN checkpoint, when it is present.
* ``SiglipEmbedder`` — a SigLIP image tower, when transformers and the model are cached.
* ``ColorPatchEmbedder`` — a deterministic CPU descriptor built from HSV colour
  histograms, a 3x3 spatial patch grid, edge energy and vertical colour bands.

The fallback exists so the pipeline, the API and pytest stay fast and dependency-light on
a CPU VPS. It is deliberately simple and explainable; it is not a face or body model.
Embeddings are always L2-normalised and the backend name is stored with every index so a
mixed-backend comparison is never presented as a match.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from envutil import env

DESCRIPTOR_NAME = "color-patch-v1"
DESCRIPTOR_DIM = 96


def _l2(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm <= 1e-9:
        return np.zeros_like(vec, dtype="float32")
    return (vec / norm).astype("float32")


def _hist(channel: np.ndarray, bins: int, ranges: tuple[float, float]) -> np.ndarray:
    hist = cv2.calcHist([channel], [0], None, [bins], list(ranges)).reshape(-1)
    total = float(hist.sum())
    return hist / total if total > 0 else hist


def _resize_crop(crop: np.ndarray, size: tuple[int, int] = (64, 128)) -> np.ndarray:
    if crop is None or crop.size == 0:
        return np.zeros((size[1], size[0], 3), dtype="uint8")
    return cv2.resize(crop, size, interpolation=cv2.INTER_AREA)


class ColorPatchEmbedder:
    """Fast deterministic appearance descriptor (HSV hist + 3x3 patches + edges)."""

    name = DESCRIPTOR_NAME
    dim = DESCRIPTOR_DIM

    def embed_bgr(self, crop_bgr: np.ndarray) -> list[float]:
        img = _resize_crop(crop_bgr)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        # Global colour distribution: hue carries jacket/vehicle colour, S/V separate
        # washed-out night frames from saturated daytime frames.
        hue = _hist(hsv[:, :, 0], 16, (0, 180))
        sat = _hist(hsv[:, :, 1], 8, (0, 256))
        val = _hist(hsv[:, :, 2], 8, (0, 256))

        # Spatial patches: a 3x3 grid of mean H/S/V plus edge energy. This is what lets
        # "person with backpack" prefer a crop whose upper body differs from the legs.
        grid = []
        h, w = img.shape[:2]
        for gy in range(3):
            for gx in range(3):
                cell = hsv[gy * h // 3 : (gy + 1) * h // 3, gx * w // 3 : (gx + 1) * w // 3]
                cell_gray = gray[gy * h // 3 : (gy + 1) * h // 3, gx * w // 3 : (gx + 1) * w // 3]
                grid.extend(
                    [
                        float(cell[:, :, 0].mean()) / 180.0,
                        float(cell[:, :, 1].mean()) / 255.0,
                        float(cell[:, :, 2].mean()) / 255.0,
                        float(cv2.Laplacian(cell_gray, cv2.CV_32F).var()) / 4000.0,
                    ]
                )

        # Vertical colour bands (head/torso/legs for people, cab/body/wheels for vehicles).
        bands = []
        for i in range(3):
            band = hsv[i * h // 3 : (i + 1) * h // 3]
            bands.extend(_hist(band[:, :, 0], 6, (0, 180)).tolist())

        vec = np.concatenate(
            [
                hue,
                sat,
                val,
                np.asarray(grid, dtype="float32"),
                np.asarray(bands, dtype="float32"),
            ]
        )
        if vec.size < self.dim:
            vec = np.pad(vec, (0, self.dim - vec.size))
        return _l2(vec[: self.dim]).tolist()

    def embed_many(self, crops: list[np.ndarray]) -> np.ndarray:
        if not crops:
            return np.zeros((0, self.dim), dtype="float32")
        return np.asarray([self.embed_bgr(c) for c in crops], dtype="float32")


class OSNetBackend:
    """Thin wrapper over the existing OSNet-AIN embedder."""

    name = "osnet-ain"

    def __init__(self, device: str | None = None, allow_download: bool = False):
        from .osnet_ain import OSNetEmbedder

        self.inner = OSNetEmbedder(device=device, allow_download=allow_download)
        self.dim = 512

    def embed_bgr(self, crop_bgr: np.ndarray) -> list[float]:
        return _l2(np.asarray(self.inner.embed_bgr(crop_bgr), dtype="float32")).tolist()

    def embed_many(self, crops: list[np.ndarray]) -> np.ndarray:
        if not crops:
            return np.zeros((0, self.dim), dtype="float32")
        return np.asarray([self.embed_bgr(c) for c in crops], dtype="float32")


class SiglipImageBackend:
    """SigLIP image tower, used only when the caller explicitly asks for it."""

    name = "siglip"

    def __init__(self, model_name: str | None = None, device: str | None = None):
        from .siglip_search import SiglipEmbedder

        self.inner = SiglipEmbedder(model_name=model_name, device=device)
        self.dim = 768

    def embed_bgr(self, crop_bgr: np.ndarray) -> list[float]:
        return _l2(self.inner.embed_images([crop_bgr])[0]).tolist()

    def embed_many(self, crops: list[np.ndarray]) -> np.ndarray:
        if not crops:
            return np.zeros((0, self.dim), dtype="float32")
        return np.asarray(self.inner.embed_images(crops), dtype="float32")


def available_osnet_checkpoint() -> bool:
    try:
        from .osnet_ain import CACHE_DIR, CKPT_NAME

        return (CACHE_DIR / CKPT_NAME).exists()
    except Exception:  # noqa: BLE001
        return False


def build_embedder(choice: str | None = None, device: str | None = None):
    """Return an appearance backend. ``auto`` prefers a local OSNet checkpoint."""
    backend = (choice or env("REID_EMBEDDER", "auto") or "auto").strip().lower()
    if backend in ("osnet", "osnet-ain", "auto") and (backend != "auto" or available_osnet_checkpoint()):
        try:
            return OSNetBackend(device=device, allow_download=backend != "auto")
        except Exception:  # noqa: BLE001
            if backend != "auto":
                raise
    if backend == "siglip":
        return SiglipImageBackend(device=device)
    return ColorPatchEmbedder()


@dataclass
class AppearanceMatch:
    score: float
    same_backend: bool


def cosine_similarity(a, b) -> float:
    va = np.asarray(a, dtype="float32")
    vb = np.asarray(b, dtype="float32")
    if va.size == 0 or vb.size == 0 or va.size != vb.size:
        return 0.0
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    return float(va @ vb / denom) if denom > 1e-9 else 0.0
