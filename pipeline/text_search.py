"""Plain-English spatial search over person/vehicle crops.

Two ranking paths share one interface:

* A SigLIP text-to-crop path when the model is available (best quality).
* A deterministic attribute path on CPU: dominant HSV colours, class words and a small
  spatial descriptor. It is explainable, offline and fast, and it never invents an
  attribute it could not measure.

Every result carries ``match_reasons`` so the UI can say *why* a crop ranked, and an
honest ``appearance: "siglip" | "attributes"`` field.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

# OpenCV HSV hue is 0-180.
COLOR_RANGES: dict[str, list[tuple[int, int]]] = {
    "red": [(0, 10), (170, 180)],
    "orange": [(11, 22)],
    "yellow": [(23, 34)],
    "green": [(35, 85)],
    "cyan": [(86, 98)],
    "blue": [(99, 130)],
    "purple": [(131, 155)],
    "pink": [(156, 169)],
}
NEUTRAL_COLORS = {"white", "black", "gray", "grey", "brown"}

COLOR_SYNONYMS = {
    "red": "red", "crimson": "red", "scarlet": "red",
    "orange": "orange",
    "yellow": "yellow", "gold": "yellow", "taxi": "yellow",
    "green": "green",
    "cyan": "cyan", "teal": "cyan", "turquoise": "cyan",
    "blue": "blue", "navy": "blue",
    "purple": "purple", "violet": "purple",
    "pink": "pink", "magenta": "pink",
    "white": "white", "silver": "gray", "grey": "gray", "gray": "gray",
    "black": "black", "dark": "black", "brown": "brown", "tan": "brown",
}

CLASS_WORDS = {
    "person": "person", "people": "person", "pedestrian": "person", "man": "person",
    "woman": "person", "child": "person", "crowd": "person", "shopper": "person",
    "someone": "person", "walker": "person",
    "car": "vehicle", "cars": "vehicle", "cab": "vehicle", "taxi": "vehicle",
    "truck": "vehicle", "van": "vehicle", "bus": "vehicle", "vehicle": "vehicle",
    "traffic": "vehicle", "motorcycle": "vehicle", "bike": "vehicle",
    "bicycle": "vehicle", "delivery": "vehicle", "suv": "vehicle",
}

ACCESSORY_WORDS = {
    "backpack": "backpack", "bag": "backpack", "rucksack": "backpack",
    "umbrella": "umbrella", "hat": "hat", "helmet": "helmet",
    "stroller": "stroller", "cart": "cart",
}


@dataclass
class QuerySpec:
    raw: str
    colors: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    accessories: list[str] = field(default_factory=list)

    @property
    def wants_person(self) -> bool:
        return "person" in self.classes

    @property
    def wants_vehicle(self) -> bool:
        return "vehicle" in self.classes


def parse_query(query: str) -> QuerySpec:
    import re

    q = (query or "").lower()
    spec = QuerySpec(raw=query or "")

    def has(word: str) -> bool:
        return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", q) is not None

    for word, canonical in COLOR_SYNONYMS.items():
        if has(word) and canonical not in spec.colors:
            spec.colors.append(canonical)
    for word, canonical in CLASS_WORDS.items():
        if has(word) and canonical not in spec.classes:
            spec.classes.append(canonical)
    for word, canonical in ACCESSORY_WORDS.items():
        if has(word) and canonical not in spec.accessories:
            spec.accessories.append(canonical)
    return spec


def _hsv_masks(hsv: np.ndarray) -> dict[str, np.ndarray]:
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    masks: dict[str, np.ndarray] = {}
    for color, ranges in COLOR_RANGES.items():
        mask = np.zeros(h.shape, dtype=np.uint8)
        for lo, hi in ranges:
            mask |= cv2.inRange(h, lo, hi)
        masks[color] = (mask > 0) & (s > 55) & (v > 35)
    masks["white"] = (s < 40) & (v > 175)
    masks["black"] = v < 55
    masks["gray"] = (s < 55) & (v >= 55) & (v <= 175)
    masks["brown"] = (((h >= 8) & (h <= 24)) & (s > 60) & (v < 155))
    return masks


def describe_attributes(crop_bgr: np.ndarray) -> dict:
    """Measured colour/aspect attributes for one crop. No learned model required."""
    if crop_bgr is None or crop_bgr.size == 0:
        return {"colors": {}, "dominant": [], "brightness": 0.0, "aspect": 0.0}
    img = cv2.resize(crop_bgr, (48, 96), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    total = float(img.shape[0] * img.shape[1])
    masks = _hsv_masks(hsv)
    fractions: dict[str, float] = {}
    for color, mask in masks.items():
        frac = float(mask.sum()) / total
        if frac > 0.02:
            fractions[color] = round(frac, 3)
    dominant = [c for c, _ in sorted(fractions.items(), key=lambda kv: -kv[1])[:3]]
    h, w = crop_bgr.shape[:2]
    return {
        "colors": fractions,
        "dominant": dominant,
        "brightness": round(float(hsv[:, :, 2].mean()) / 255.0, 3),
        "aspect": round(w / max(1, h), 3),
    }


def color_score(attrs: dict, color: str) -> float:
    """0..1 overlap between a requested colour and the measured crop colours."""
    fractions = (attrs or {}).get("colors") or {}
    if not fractions:
        return 0.0
    if color in NEUTRAL_COLORS:
        return float(fractions.get(color, 0.0))
    return float(fractions.get(color, 0.0))


def _class_matches(spec: QuerySpec, class_name: str) -> tuple[bool, str]:
    cls = (class_name or "").lower()
    if not spec.classes:
        return True, "no class constraint"
    if cls == "person" and spec.wants_person:
        return True, "person"
    if cls != "person" and spec.wants_vehicle:
        return True, "vehicle"
    if cls in spec.classes:
        return True, cls
    return False, "class mismatch"


def rank_by_attributes(
    query: str,
    items: list[dict],
    *,
    k: int = 10,
    cluster: str | None = None,
) -> list[dict]:
    spec = parse_query(query)
    ranked = []
    for item in items:
        if cluster and item.get("cluster") != cluster:
            continue
        cls = item.get("class_name") or ""
        ok, class_reason = _class_matches(spec, cls)
        if not ok:
            continue
        attrs = item.get("attrs") or {}
        reasons = [class_reason]
        score = 0.42 if spec.classes else 0.18
        if spec.colors:
            best_color, best = "", 0.0
            for color in spec.colors:
                value = color_score(attrs, color)
                if value > best:
                    best, best_color = value, color
            score += 0.50 * min(1.0, best * 1.6)
            if best > 0.05:
                reasons.append(f"{best_color} {round(best * 100)}%")
            else:
                reasons.append(f"no {spec.colors[0]} pixels")
        else:
            score += 0.12
        if spec.accessories:
            # The CPU path cannot verify accessories; say so rather than guess.
            reasons.append(f"{spec.accessories[0]} unverified")
            score += 0.03
        score += 0.06 * float(item.get("confidence") or 0.0)
        ranked.append(
            {
                **item,
                "score": round(min(0.99, score), 4),
                "match_reasons": reasons,
                "appearance": "attributes",
            }
        )
    ranked.sort(key=lambda r: (-float(r["score"]), -(float(r.get("timestamp") or 0))))
    return ranked[:k]


def rank_items(
    query: str,
    items: list[dict],
    *,
    text_embedder=None,
    k: int = 10,
    cluster: str | None = None,
) -> list[dict]:
    """Rank crops with SigLIP when available, blended with measured attributes."""
    spec = parse_query(query)
    if text_embedder is None:
        return rank_by_attributes(query, items, k=k, cluster=cluster)

    try:
        q = np.asarray(text_embedder.embed_text(query), dtype="float32")
    except Exception:  # noqa: BLE001
        return rank_by_attributes(query, items, k=k, cluster=cluster)

    ranked = []
    for item in items:
        if cluster and item.get("cluster") != cluster:
            continue
        ok, class_reason = _class_matches(spec, item.get("class_name") or "")
        if spec.classes and not ok:
            continue
        emb = item.get("embedding") or []
        if not emb:
            continue
        v = np.asarray(emb, dtype="float32")
        denom = float(np.linalg.norm(q) * np.linalg.norm(v))
        cosine = float(q @ v / denom) if denom > 1e-9 else 0.0
        attrs = item.get("attrs") or {}
        reasons = ["siglip text match"]
        attr_score = 0.0
        if spec.colors:
            best = max(color_score(attrs, c) for c in spec.colors)
            attr_score = min(1.0, best * 1.6)
            if best > 0.05:
                reasons.append(f"{spec.colors[0]} {round(best * 100)}%")
        score = 0.78 * max(0.0, cosine) + 0.18 * attr_score + 0.04 * float(item.get("confidence") or 0.0)
        ranked.append(
            {
                **item,
                "score": round(min(0.99, score), 4),
                "match_reasons": reasons,
                "appearance": "siglip",
            }
        )
    ranked.sort(key=lambda r: (-float(r["score"]), -(float(r.get("timestamp") or 0))))
    return ranked[:k]
