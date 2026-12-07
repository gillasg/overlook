"""Watchlist and alert-rule engine.

Rules are evaluated against the live detection overlay only, so an alert always means a
real-time condition. Three demo rules ship enabled and can be toggled, edited or removed
from the alerts drawer.
"""

from __future__ import annotations

import copy
import re
import time
from collections import deque

from .search import live_class_matches

RULE_TYPES = ("crowd_threshold", "query_match", "dwell")

DEFAULT_RULES: list[dict] = [
    {
        "id": "crowd-surge",
        "name": "Crowd surge",
        "type": "crowd_threshold",
        "enabled": True,
        "threshold": 8,
        "class_name": "person",
        "camera_id": "all",
        "query": None,
        "cooldown_s": 30,
        "window_start": None,
        "window_end": None,
    },
    {
        "id": "dwell-watch",
        "name": "Dwell watch",
        "type": "dwell",
        "enabled": True,
        "threshold": 20,
        "class_name": "any",
        "camera_id": "all",
        "query": None,
        "cooldown_s": 45,
        "window_start": None,
        "window_end": None,
    },
    {
        "id": "query-watch",
        "name": "Yellow cab watch",
        "type": "query_match",
        "enabled": True,
        "threshold": 1,
        "class_name": "any",
        "camera_id": "all",
        "query": "yellow cab",
        "cooldown_s": 40,
        "window_start": None,
        "window_end": None,
    },
]

DEFAULTS = {
    "name": "Custom rule",
    "type": "crowd_threshold",
    "enabled": True,
    "threshold": 3,
    "class_name": "any",
    "camera_id": "all",
    "query": None,
    "cooldown_s": 30,
    "window_start": None,
    "window_end": None,
}


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "rule").lower()).strip("-")
    return slug[:28] or "rule"


def _within_window(rule: dict, now: float) -> bool:
    start, end = rule.get("window_start"), rule.get("window_end")
    if not start or not end:
        return True
    try:
        sh, sm = (int(v) for v in str(start).split(":")[:2])
        eh, em = (int(v) for v in str(end).split(":")[:2])
    except (TypeError, ValueError):
        return True
    local = time.localtime(now)
    minutes = local.tm_hour * 60 + local.tm_min
    start_m, end_m = sh * 60 + sm, eh * 60 + em
    if start_m <= end_m:
        return start_m <= minutes < end_m
    return minutes >= start_m or minutes < end_m


def _normalize(payload: dict, base: dict | None = None) -> dict:
    rule = {**DEFAULTS, **(base or {}), **(payload or {})}
    if rule["type"] not in RULE_TYPES:
        raise ValueError(f"unknown rule type {rule['type']!r}")
    try:
        rule["threshold"] = max(1, int(rule["threshold"]))
    except (TypeError, ValueError) as exc:
        raise ValueError("threshold must be a positive integer") from exc
    try:
        rule["cooldown_s"] = max(0, int(rule.get("cooldown_s") or 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("cooldown_s must be an integer") from exc
    rule["enabled"] = bool(rule.get("enabled", True))
    for key in ("name", "class_name", "camera_id", "query", "window_start", "window_end"):
        value = rule.get(key)
        rule[key] = str(value).strip() if value not in (None, "") else None
    if not rule.get("name"):
        rule["name"] = "Custom rule"
    if not rule.get("class_name"):
        rule["class_name"] = "any"
    if not rule.get("camera_id"):
        rule["camera_id"] = "all"
    return rule


def _class_ok(rule_class: str | None, class_name: str) -> bool:
    rule_class = (rule_class or "any").lower()
    class_name = (class_name or "").lower()
    if rule_class in ("any", "all", ""):
        return True
    if rule_class == "vehicle":
        return class_name not in ("person", "pedestrian")
    if rule_class == "person":
        return class_name in ("person", "pedestrian")
    return class_name == rule_class


class AlertEngine:
    def __init__(self, rules: list[dict] | None = None):
        self._seq = 0
        self.reset(rules)

    def reset(self, rules: list[dict] | None = None) -> None:
        self.rules = [_normalize(rule) for rule in copy.deepcopy(rules or DEFAULT_RULES)]
        self.events: deque[dict] = deque(maxlen=120)
        self._last_fired: dict[str, float] = {}

    def list_rules(self) -> list[dict]:
        return copy.deepcopy(self.rules)

    def get_rule(self, rule_id: str) -> dict | None:
        return next((r for r in self.rules if r["id"] == rule_id), None)

    def add_rule(self, payload: dict) -> dict:
        rule = _normalize(payload)
        base = _slug(rule.get("name") or "rule")
        rule_id = base
        suffix = 2
        while self.get_rule(rule_id):
            rule_id = f"{base}-{suffix}"
            suffix += 1
        rule["id"] = rule_id
        self.rules.append(rule)
        return copy.deepcopy(rule)

    def update_rule(self, rule_id: str, patch: dict) -> dict | None:
        for index, rule in enumerate(self.rules):
            if rule["id"] != rule_id:
                continue
            updated = _normalize({**patch, "id": rule_id}, base=rule)
            updated["id"] = rule_id
            self.rules[index] = updated
            return copy.deepcopy(updated)
        return None

    def delete_rule(self, rule_id: str) -> bool:
        before = len(self.rules)
        self.rules = [r for r in self.rules if r["id"] != rule_id]
        self.events = deque((e for e in self.events if e["rule_id"] != rule_id), maxlen=120)
        return len(self.rules) != before

    def _event(self, rule: dict, message: str, now: float, **data) -> dict:
        self._seq += 1
        event = {
            "id": f"evt-{int(now)}-{self._seq}",
            "rule_id": rule["id"],
            "rule_name": rule["name"],
            "type": rule["type"],
            "message": message,
            "timestamp": now,
            "source": "live",
            "label": "LIVE",
            "severity": "warn",
            **data,
        }
        self.events.appendleft(event)
        return event

    def evaluate(self, live_tracks: list[dict], now: float | None = None) -> list[dict]:
        """Evaluate every enabled rule against current live tracks."""
        now = now or time.time()
        tracks = [t for t in (live_tracks or []) if t.get("active", True)]
        fired: list[dict] = []
        for rule in self.rules:
            if not rule["enabled"]:
                continue
            if not _within_window(rule, now):
                continue
            last = self._last_fired.get(rule["id"], 0.0)
            if rule["cooldown_s"] and now - last < rule["cooldown_s"]:
                continue

            camera_id = rule.get("camera_id") or "all"
            scoped = [
                t
                for t in tracks
                if camera_id == "all" or t.get("camera_id") == camera_id
            ]
            event = None

            if rule["type"] == "crowd_threshold":
                matched = [t for t in scoped if _class_ok(rule["class_name"], t.get("class_name", ""))]
                if len(matched) >= rule["threshold"]:
                    camera = camera_id if camera_id != "all" else "the live grid"
                    event = self._event(
                        rule,
                        f"{len(matched)} {rule['class_name']} at {camera} (limit {rule['threshold']})",
                        now,
                        count=len(matched),
                        threshold=rule["threshold"],
                        camera_id=camera_id,
                        class_name=rule["class_name"],
                    )

            elif rule["type"] == "dwell":
                matched = [
                    t
                    for t in scoped
                    if _class_ok(rule["class_name"], t.get("class_name", ""))
                    and float(t.get("duration") or 0.0) >= rule["threshold"]
                ]
                if matched:
                    longest = max(matched, key=lambda t: float(t.get("duration") or 0.0))
                    event = self._event(
                        rule,
                        f"{longest.get('class_name', 'entity')} {longest.get('id', '?')} "
                        f"dwelling {float(longest.get('duration') or 0):.0f}s at "
                        f"{longest.get('camera_id', 'camera')}",
                        now,
                        count=len(matched),
                        threshold=rule["threshold"],
                        camera_id=longest.get("camera_id"),
                        track_id=longest.get("id"),
                        class_name=longest.get("class_name"),
                        duration=round(float(longest.get("duration") or 0.0), 1),
                    )

            elif rule["type"] == "query_match" and rule.get("query"):
                matched = [t for t in scoped if live_class_matches(rule["query"], t.get("class_name", ""))]
                if len(matched) >= rule["threshold"]:
                    event = self._event(
                        rule,
                        f"{len(matched)} live match(es) for “{rule['query']}”",
                        now,
                        count=len(matched),
                        threshold=rule["threshold"],
                        camera_id=camera_id,
                        query=rule["query"],
                        track_ids=[t.get("id") for t in matched[:5]],
                    )

            if event:
                self._last_fired[rule["id"]] = now
                fired.append(event)
        return fired

    def test_rule(self, rule_id: str, now: float | None = None) -> dict | None:
        rule = self.get_rule(rule_id)
        if not rule:
            return None
        now = now or time.time()
        event = self._event(
            rule,
            f"TEST · {rule['name']} rule checks out",
            now,
            count=rule["threshold"],
            threshold=rule["threshold"],
            camera_id=rule.get("camera_id") or "all",
            class_name=rule.get("class_name"),
            test=True,
        )
        self._last_fired[rule["id"]] = now
        return event

    def snapshot(self) -> dict:
        return {
            "rules": self.list_rules(),
            "events": list(self.events),
            "counts": {
                "rules": len(self.rules),
                "enabled": sum(1 for r in self.rules if r["enabled"]),
                "events": len(self.events),
            },
        }


alerts = AlertEngine()
