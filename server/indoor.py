"""Indoor replay payload loader for the Security console.

Author: Angad Gill

Preferred source is the replay artifact at ``data/indoor_demo/indoor.json``
(written by the benchmark/replay worker). When that file is absent the bundled
synthetic demo at ``web/indoor-demo.json`` is served instead, so the console is
demonstrable on its own. Swapping in real artifacts needs no UI change: drop
the real file in place and it is picked up on the next request.
"""

from __future__ import annotations

import json
from pathlib import Path

DATA_INDOOR = Path("data") / "indoor_demo" / "indoor.json"
WEB_INDOOR_FALLBACK = Path("web") / "indoor-demo.json"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_indoor_payload(data_path: Path | None = None, fallback_path: Path | None = None):
    """Return the indoor payload dict, preferring the replay artifact."""
    data_path = data_path or DATA_INDOOR
    fallback_path = fallback_path or WEB_INDOOR_FALLBACK
    payload = _read_json(data_path)
    if isinstance(payload, dict) and payload.get("cameras"):
        payload.setdefault("source", "data/indoor_demo/indoor.json")
        return payload
    payload = _read_json(fallback_path)
    if isinstance(payload, dict) and payload.get("cameras"):
        payload.setdefault("source", "web/indoor-demo.json (bundled synthetic fallback)")
        return payload
    return {
        "synthetic": True,
        "label": "No indoor replay artifact found",
        "source": None,
        "floor": {"id": "floor-1", "name": "Level 1", "width_m": 36, "height_m": 24},
        "cameras": [],
        "zones": [],
        "detections": [],
        "headcounts": {},
        "searchIndex": [],
        "reid": {"threshold": 0.72, "candidates": []},
        "opsReport15m": None,
        "timeline": {"duration_s": 3600, "start_label": "09:00"},
    }
