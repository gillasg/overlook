"""SigLIP crop/text embeddings and the plain-English search index."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

DEFAULT_MODEL = "google/siglip-base-patch16-224"


class SiglipEmbedder:
    def __init__(self, model_name: str | None = None, device: str | None = None):
        import torch
        from transformers import SiglipModel, SiglipProcessor

        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model_name = model_name or DEFAULT_MODEL
        self.processor = SiglipProcessor.from_pretrained(self.model_name)
        self.model = SiglipModel.from_pretrained(self.model_name).to(self.device).eval()
        self.torch = torch

    @staticmethod
    def _to_pil(images_bgr):
        import cv2
        from PIL import Image

        out = []
        for img in images_bgr:
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            out.append(Image.fromarray(rgb))
        return out

    def embed_images(self, images_bgr: list[np.ndarray], batch_size: int = 8) -> np.ndarray:
        feats = []
        for i in range(0, len(images_bgr), batch_size):
            batch = self._to_pil(images_bgr[i : i + batch_size])
            inputs = self.processor(images=batch, return_tensors="pt").to(self.device)
            with self.torch.no_grad():
                f = self._tensor(self.model.get_image_features(**inputs))
            f = f / f.norm(p=2, dim=-1, keepdim=True)
            feats.append(f.cpu().numpy().astype("float32"))
        return np.concatenate(feats, axis=0) if feats else np.zeros((0, 768), dtype="float32")

    @staticmethod
    def _tensor(out):
        """Transformers 4 returns a tensor; 5 returns a model output object."""
        if hasattr(out, "pooler_output"):
            return out.pooler_output
        if isinstance(out, tuple):
            return out[0]
        return out

    def embed_text(self, query: str) -> np.ndarray:
        inputs = self.processor(
            text=[query], padding="max_length", truncation=True, return_tensors="pt"
        ).to(self.device)
        with self.torch.no_grad():
            f = self._tensor(self.model.get_text_features(**inputs))
        f = f / f.norm(p=2, dim=-1, keepdim=True)
        return f[0].cpu().numpy().astype("float32")


@dataclass
class SearchItem:
    track_id: str
    entity_id: str
    camera_id: str
    cluster: str
    class_name: str
    t: float
    lat: float
    lon: float
    crop: str
    embedding: list[float] = field(repr=False, default_factory=list)
    attrs: dict = field(default_factory=dict)


class SearchIndex:
    """Cosine index over SigLIP crop embeddings; serialises to one small JSON file.

    When stored embeddings are absent (or SigLIP cannot load), the index falls back to
    the measured colour/class attributes in ``pipeline.text_search``. The backend name is
    part of the payload so the UI can label a result honestly.
    """

    def __init__(self, items: list[SearchItem] | None = None, model_name: str | None = None):
        self.items = items or []
        self.model_name = model_name or DEFAULT_MODEL
        self._embedder: SiglipEmbedder | None = None
        self._matrix: np.ndarray | None = None

    @property
    def embedder(self) -> SiglipEmbedder:
        if self._embedder is None:
            self._embedder = SiglipEmbedder(self.model_name)
        return self._embedder

    def add(self, item: SearchItem) -> None:
        self.items.append(item)
        self._matrix = None

    def _rebuild(self) -> None:
        if self.items and any(it.embedding for it in self.items):
            width = max(len(it.embedding) for it in self.items)
            rows = [
                it.embedding + [0.0] * (width - len(it.embedding)) if it.embedding else [0.0] * width
                for it in self.items
            ]
            self._matrix = np.asarray(rows, dtype="float32")
            norms = np.linalg.norm(self._matrix, axis=1, keepdims=True)
            self._matrix = self._matrix / np.maximum(norms, 1e-8)
        else:
            self._matrix = None

    def search(self, query: str, k: int = 10, cluster: str | None = None) -> list[dict]:
        if not self.items:
            return []
        rows = [
            {
                "track_id": it.track_id,
                "entity_id": it.entity_id,
                "camera_id": it.camera_id,
                "cluster": it.cluster,
                "class_name": it.class_name,
                "t": it.t,
                "lat": it.lat,
                "lon": it.lon,
                "crop": it.crop,
                "embedding": it.embedding,
                "attrs": it.attrs,
                "confidence": 0.0,
                "timestamp": it.t,
            }
            for it in self.items
        ]
        text_embedder = None
        if any(it.embedding for it in self.items):
            try:
                text_embedder = self.embedder
            except Exception:  # noqa: BLE001
                text_embedder = None
        from .text_search import rank_items

        ranked = rank_items(query, rows, text_embedder=text_embedder, k=k, cluster=cluster)
        out = []
        for row in ranked:
            out.append(
                {
                    "track_id": row["track_id"],
                    "entity_id": row["entity_id"],
                    "camera_id": row["camera_id"],
                    "cluster": row["cluster"],
                    "class_name": row["class_name"],
                    "t": row["t"],
                    "lat": row["lat"],
                    "lon": row["lon"],
                    "crop": row["crop"],
                    "score": row["score"],
                    "match_reasons": row.get("match_reasons", []),
                    "appearance": row.get("appearance", "attributes"),
                }
            )
        return out

    def save(self, path: Path | str) -> None:
        payload = {
            "model": self.model_name,
            "items": [
                {
                    "track_id": it.track_id,
                    "entity_id": it.entity_id,
                    "camera_id": it.camera_id,
                    "cluster": it.cluster,
                    "class_name": it.class_name,
                    "t": round(it.t, 3),
                    "lat": round(it.lat, 7),
                    "lon": round(it.lon, 7),
                    "crop": it.crop,
                    "embedding": [round(float(v), 5) for v in it.embedding],
                    "attrs": it.attrs,
                }
                for it in self.items
            ],
        }
        Path(path).write_text(json.dumps(payload, separators=(",", ":")) + "\n")

    @classmethod
    def load(cls, path: Path | str) -> "SearchIndex":
        data = json.loads(Path(path).read_text())
        items = [
            SearchItem(
                track_id=d["track_id"],
                entity_id=d["entity_id"],
                camera_id=d["camera_id"],
                cluster=d["cluster"],
                class_name=d["class_name"],
                t=d["t"],
                lat=d["lat"],
                lon=d["lon"],
                crop=d["crop"],
                embedding=d["embedding"],
                attrs=d.get("attrs") or {},
            )
            for d in data.get("items", [])
        ]
        idx = cls(items, data.get("model"))
        idx._rebuild()
        return idx


def cosine(a, b) -> float:
    a = np.asarray(a, dtype="float32")
    b = np.asarray(b, dtype="float32")
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b / denom) if denom else 0.0


def softmax_temperature(scores: list[float], t: float = 0.05) -> list[float]:
    if not scores:
        return []
    m = max(scores)
    exps = [math.exp((s - m) / t) for s in scores]
    z = sum(exps)
    return [e / z for e in exps]
