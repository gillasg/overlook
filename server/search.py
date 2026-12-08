"""Live/historical search matching, time windows and result ordering."""

from __future__ import annotations

import time

MODE_VALUES = ("all", "live", "historical")
WINDOW_VALUES = ("5m", "1h", "24h", "all")
SORT_VALUES = ("relevance", "live", "recent")

WINDOW_SECONDS: dict[str, int | None] = {
    "5m": 5 * 60,
    "1h": 60 * 60,
    "24h": 24 * 60 * 60,
    "all": None,
}

PERSON_CLASSES = {"person", "pedestrian"}
VEHICLE_CLASSES = {"car", "truck", "bus", "motorcycle", "bicycle", "vehicle"}

PERSON_WORDS = {
    "person", "people", "pedestrian", "man", "woman", "child", "crowd", "shopper",
    "jacket", "coat", "backpack", "bag", "hoodie", "walking",
}
VEHICLE_WORDS = {
    "car", "cars", "cab", "taxi", "truck", "van", "bus", "vehicle", "traffic",
    "motorcycle", "bike", "delivery", "license",
}


def live_class_matches(query: str, class_name: str) -> bool:
    """Keyword match used for live detections, which have no stored crop embedding."""
    q = (query or "").lower()
    cls = (class_name or "").lower()
    if not q or not cls:
        return False
    if cls in PERSON_CLASSES and any(word in q for word in PERSON_WORDS):
        return True
    if cls in VEHICLE_CLASSES and any(word in q for word in VEHICLE_WORDS):
        return True
    return cls in q


def _source(item: dict) -> str:
    return item.get("source") or "archive"


def prepare_results(results: list[dict], now: float | None = None) -> list[dict]:
    """Fill source badges, timestamps and relative ages on a mixed result list."""
    now = now or time.time()
    prepared: list[dict] = []
    for raw in results or []:
        item = dict(raw)
        source = "live" if _source(item) == "live" else "archive"
        item["source"] = source
        item["live"] = source == "live"
        item["label"] = "LIVE" if source == "live" else "ARCHIVE"
        timestamp = item.get("timestamp")
        if timestamp is None:
            timestamp = item.get("t")
        if timestamp is not None:
            try:
                item["timestamp"] = float(timestamp)
                item["age_s"] = round(max(0.0, now - float(timestamp)), 1)
            except (TypeError, ValueError):
                item["timestamp"] = None
                item["age_s"] = None
        else:
            item["timestamp"] = None
            item["age_s"] = None
        prepared.append(item)
    return prepared


def filter_results(
    results: list[dict],
    *,
    mode: str = "all",
    window: str = "all",
    sort: str = "relevance",
    now: float | None = None,
    k: int = 10,
) -> list[dict]:
    """Apply mode, time-window and sort options, then truncate to ``k``."""
    mode = mode if mode in MODE_VALUES else "all"
    window = window if window in WINDOW_VALUES else "all"
    sort = sort if sort in SORT_VALUES else "relevance"
    now = now or time.time()

    items = prepare_results(results, now)

    if mode == "live":
        items = [r for r in items if r["source"] == "live"]
    elif mode == "historical":
        items = [r for r in items if r["source"] == "archive"]

    limit = WINDOW_SECONDS[window]
    if limit is not None:
        items = [r for r in items if r.get("age_s") is not None and r["age_s"] <= limit]

    def score(r: dict) -> float:
        try:
            return float(r.get("score") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def stamp(r: dict) -> float:
        try:
            return float(r.get("timestamp") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    if sort == "live":
        items.sort(key=lambda r: (0 if r["source"] == "live" else 1, -score(r)))
    elif sort == "recent":
        items.sort(key=lambda r: (-stamp(r), -score(r)))
    else:
        items.sort(key=lambda r: (-score(r), -stamp(r)))

    return items[: max(1, k)]


def source_counts(results: list[dict]) -> dict:
    live = sum(1 for r in results if _source(r) == "live")
    return {"live": live, "archive": len(results) - live, "total": len(results)}


def parse_nl_query(query: str):
    """Expose the shared colour/class/accessory parser to the API layer."""
    from pipeline.text_search import parse_query

    return parse_query(query)


def search_highlights(results: list[dict]) -> list[dict]:
    """Map pins for the top ranked results, with honest provenance labels."""
    highlights = []
    for item in results:
        lat, lon = item.get("lat"), item.get("lon")
        if lat is None or lon is None:
            continue
        highlights.append(
            {
                "track_id": item.get("track_id"),
                "camera_id": item.get("camera_id"),
                "lat": lat,
                "lon": lon,
                "score": item.get("score"),
                "source": item.get("source"),
                "label": item.get("label"),
            }
        )
    return highlights
