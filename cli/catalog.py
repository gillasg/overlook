"""Offline catalog/data access for the Overlook CLI.

This layer reads the verified on-disk stores directly (``config/clusters.json``,
``data/global_catalog.json``, replay tracks, the search index and the
track-events SQLite DB) using only the standard library.  It is the fallback
when the HTTP service is stopped, and the ``--offline`` source on demand.
Missing optional caches degrade to empty; a missing required verified config
is an honest error naming the path.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from .errors import CliError, EXIT_ERROR, not_found

COUNTRY_NAMES = {
    "JP": "Japan",
    "US": "United States",
    "FI": "Finland",
    "HK": "Hong Kong",
    "AU": "Australia",
}
NAME_TO_COUNTRY_CODE = {name.lower(): code for code, name in COUNTRY_NAMES.items()}
NAME_TO_COUNTRY_CODE.update({"usa": "US", "united states of america": "US"})

# Subset of pipeline/text_search.py synonyms, kept stdlib-only so the CLI
# never imports torch/OpenCV just to parse a query.
COLOR_SYNONYMS = {
    "red": "red", "crimson": "red", "scarlet": "red",
    "orange": "orange",
    "yellow": "yellow", "gold": "yellow", "taxi": "yellow",
    "green": "green", "cyan": "cyan", "teal": "cyan", "turquoise": "cyan",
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
VEHICLE_CLASSES = {"car", "truck", "bus", "motorcycle", "vehicle"}


def parse_text_query(query: str) -> dict[str, list[str]]:
    q = (query or "").lower()

    def has(word: str) -> bool:
        return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", q) is not None

    colors: list[str] = []
    for word, canonical in COLOR_SYNONYMS.items():
        if has(word) and canonical not in colors:
            colors.append(canonical)
    classes: list[str] = []
    for word, canonical in CLASS_WORDS.items():
        if has(word) and canonical not in classes:
            classes.append(canonical)
    accessories: list[str] = []
    for word, canonical in ACCESSORY_WORDS.items():
        if has(word) and canonical not in accessories:
            accessories.append(canonical)
    return {"colors": colors, "classes": classes, "accessories": accessories}


def _country_match(country: str | None, wanted: str) -> bool:
    if not country or not wanted:
        return False
    q = wanted.strip().lower()
    code = NAME_TO_COUNTRY_CODE.get(q, q.upper())
    return country.lower() == q or country.upper() == code


class Catalog:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._cache: dict[str, Any] = {}

    # ------------------------------------------------------------------ paths
    @property
    def config_path(self) -> Path:
        return self.root / "config" / "clusters.json"

    @property
    def global_catalog_path(self) -> Path:
        return self.root / "data" / "global_catalog.json"

    @property
    def replay_path(self) -> Path:
        return self.root / "data" / "tracks" / "replay.jsonl"

    @property
    def search_index_path(self) -> Path:
        return self.root / "data" / "tracks" / "search_index.json"

    @property
    def track_events_db(self) -> Path:
        return self.root / "data" / "track_events.db"

    @property
    def status_path(self) -> Path:
        return self.root / "data" / "status.json"

    def _load_json(self, key: str, path: Path, required: bool) -> Any:
        if key in self._cache:
            return self._cache[key]
        if not path.exists():
            if required:
                raise CliError(
                    f"catalog file missing: {path} (run from the overlook repo or pass --root PATH)",
                    EXIT_ERROR,
                )
            self._cache[key] = None
            return None
        try:
            data = json.loads(path.read_text())
        except (ValueError, OSError) as exc:
            raise CliError(f"catalog file unreadable: {path}: {exc}", EXIT_ERROR) from exc
        self._cache[key] = data
        return data

    def config(self) -> dict:
        return self._load_json("config", self.config_path, required=True)

    def global_catalog(self) -> dict:
        data = self._load_json("global", self.global_catalog_path, required=False)
        return data if isinstance(data, dict) else {"clusters": [], "cameras": []}

    def replay(self) -> dict:
        data = self._load_json("replay", self.replay_path, required=False)
        return data if isinstance(data, dict) else {"tracks": [], "entities": [], "trajectories": []}

    def search_index(self) -> dict:
        data = self._load_json("search_index", self.search_index_path, required=False)
        return data if isinstance(data, dict) else {"model": None, "items": []}

    def status(self) -> dict:
        data = self._load_json("status", self.status_path, required=False)
        if isinstance(data, dict) and isinstance(data.get("cameras"), dict):
            return data["cameras"]
        return {}

    # --------------------------------------------------------------- clusters
    def clusters(self) -> list[dict]:
        out: dict[str, dict] = {}
        counts: dict[str, int] = {}
        for cam in self.cameras():
            counts[cam["cluster"]] = counts.get(cam["cluster"], 0) + 1
        for cid, meta in (self.config().get("clusters") or {}).items():
            out[cid] = {
                "id": cid,
                "name": meta.get("name"),
                "city": meta.get("city"),
                "country": meta.get("country"),
                "center": meta.get("center"),
                "corridor_m": meta.get("corridor_m"),
                "camera_count": 0,
                "description": meta.get("description"),
                "origin": "config",
            }
        for meta in self.global_catalog().get("clusters") or []:
            cid = meta.get("id")
            if not cid or cid in out:
                continue
            out[cid] = {**meta, "origin": "global_catalog"}
        for cid, meta in out.items():
            meta["camera_count"] = counts.get(cid, meta.get("camera_count") or 0)
        return sorted(out.values(), key=lambda m: (str(m.get("country")), str(m.get("city")), str(m["id"])))

    def cluster_meta(self) -> dict[str, dict]:
        return {c["id"]: c for c in self.clusters()}

    # ---------------------------------------------------------------- cameras
    def cameras(self) -> list[dict]:
        if "cameras" in self._cache:
            return self._cache["cameras"]
        status = self.status()
        out: list[dict] = []
        seen: set[str] = set()

        for cid, cluster in (self.config().get("clusters") or {}).items():
            for cam in cluster.get("cameras") or []:
                source = cam.get("source") or {}
                pose = cam.get("pose") or {}
                resolution = (
                    f"{pose.get('image_w')}x{pose.get('image_h')}"
                    if pose.get("image_w") and pose.get("image_h")
                    else None
                )
                st = status.get(cam["id"]) or {}
                item = {
                    "id": cam["id"],
                    "name": cam.get("name"),
                    "operator": cam.get("operator"),
                    "cluster": cid,
                    "cluster_name": cluster.get("name"),
                    "city": cluster.get("city"),
                    "country": cluster.get("country"),
                    "country_name": COUNTRY_NAMES.get(str(cluster.get("country") or "").upper()),
                    "lat": cam.get("lat"),
                    "lon": cam.get("lon"),
                    "heading_deg": cam.get("heading_deg"),
                    "fov_deg": cam.get("fov_deg"),
                    "source_kind": source.get("kind"),
                    "source_label": source.get("kind"),
                    "source_url": source.get("watch_url") or source.get("page_url"),
                    "tier": cam.get("tier"),
                    "resolution": resolution,
                    "fps": source.get("fps"),
                    "feed_verified_live": bool(source.get("verified_live")),
                    "snapshot_only": bool(source.get("snapshot_only")),
                    "online": st.get("state", "online") in ("online", "degraded") if st else None,
                    "origin": "config",
                }
                out.append(item)
                seen.add(item["id"])

        meta_by_id = {m["id"]: m for m in self.global_catalog().get("clusters") or [] if m.get("id")}
        for cam in self.global_catalog().get("cameras") or []:
            cid = cam.get("id")
            if not cid or cid in seen:
                continue
            source = cam.get("source") or {}
            meta = meta_by_id.get(cam.get("cluster")) or {}
            st = status.get(cid) or {}
            out.append(
                {
                    "id": cid,
                    "name": cam.get("name"),
                    "operator": cam.get("operator"),
                    "cluster": cam.get("cluster"),
                    "cluster_name": meta.get("name"),
                    "city": cam.get("city") or meta.get("city"),
                    "country": meta.get("country"),
                    "country_name": COUNTRY_NAMES.get(str(meta.get("country") or "").upper()),
                    "lat": cam.get("lat"),
                    "lon": cam.get("lon"),
                    "heading_deg": cam.get("heading_deg"),
                    "fov_deg": cam.get("fov_deg"),
                    "source_kind": source.get("kind"),
                    "source_label": source.get("kind"),
                    "source_url": source.get("image_url") or source.get("page_url"),
                    "tier": cam.get("tier"),
                    "resolution": cam.get("resolution"),
                    "fps": source.get("fps"),
                    "feed_verified_live": bool(source.get("verified_live")),
                    "snapshot_only": bool(source.get("snapshot_only", True)),
                    "online": st.get("state", "online") in ("online", "degraded") if st else None,
                    "origin": "global_catalog",
                }
            )
            seen.add(cid)
        out.sort(key=lambda c: (str(c.get("country")), str(c.get("city")), str(c.get("cluster")), str(c["id"])))
        self._cache["cameras"] = out
        return out

    def camera(self, camera_id: str) -> dict:
        for cam in self.cameras():
            if cam["id"] == camera_id:
                return cam
        raise not_found(f"unknown camera {camera_id}")

    # ----------------------------------------------------------------- tracks
    def replay_tracks(self, cluster: str | None = None) -> list[dict]:
        tracks = self.replay().get("tracks") or []
        if cluster and cluster != "all":
            tracks = [t for t in tracks if t.get("cluster") == cluster]
        return tracks

    def snapshot(
        self, cluster: str | None = None, active_only: bool = False, now: float | None = None
    ) -> dict:
        now = now or time.time()
        replay = self.replay()
        epoch = float(replay.get("generated_at") or now)
        tracks = self.replay_tracks(cluster)
        loop = max(10.0, max((float(t.get("duration") or 0.0) for t in tracks), default=4.0) + 5.0)
        out = []
        for tr in tracks:
            dur = max(0.0, float(tr.get("duration") or 0.0))
            phase = (int(hashlib.sha256(str(tr["id"]).encode()).hexdigest()[:12], 16) % 10_000) / 10_000.0 * loop
            local = (now - epoch + phase) % loop
            active = local <= dur + 0.35
            item = {k: v for k, v in tr.items() if k != "observations"}
            item.update(
                {
                    "active": active,
                    "is_live": False,
                    "source": "archive",
                    "label": "ARCHIVE",
                    "t": round(min(local, dur), 2),
                }
            )
            out.append(item)
        if active_only:
            out = [t for t in out if t["active"]]
        persons = sum(1 for t in out if t.get("class_name") == "person")
        return {
            "mode": "replay-offline",
            "cluster": cluster or "all",
            "tracks": out,
            "stats": {
                "active": sum(1 for t in out if t["active"]),
                "persons": persons,
                "vehicles": len(out) - persons,
                "total": len(out),
                "entities": len({t.get("entity_id") for t in out}),
                "trajectories": len(replay.get("trajectories") or []),
            },
            "note": "offline replay snapshot; active flags use the replay clock, not a live overlay",
        }

    def camera_timeline(self, camera_id: str, limit: int = 0) -> dict:
        cam = self.camera(camera_id)
        tracks = [t for t in self.replay_tracks() if t.get("camera_id") == camera_id]
        tracks.sort(key=lambda t: float(t.get("started_at") or 0))
        items = [
            {
                "track_id": t.get("id"),
                "camera_id": camera_id,
                "cluster": t.get("cluster"),
                "class_name": t.get("class_name"),
                "confidence": t.get("confidence"),
                "started_at": t.get("started_at"),
                "duration": t.get("duration"),
                "source": "archive",
            }
            for t in tracks
        ]
        if limit:
            items = items[-limit:]
        return {"camera_id": camera_id, "camera_name": cam.get("name"), "count": len(items), "tracks": items}

    # ----------------------------------------------------------------- search
    def search_text(
        self,
        query: str,
        cluster: str | None = None,
        k: int = 10,
        mode: str = "all",
    ) -> dict:
        spec = parse_text_query(query)
        payload: dict[str, Any] = {
            "query": query,
            "cluster": cluster or "all",
            "mode": mode,
            "parsed": spec,
            "results": [],
            "counts": {"live": 0, "archive": 0, "total": 0},
        }
        if mode == "live":
            payload["note"] = "live search needs the running service; offline index holds archive crops only"
            return payload
        ranked = []
        for item in self.search_index().get("items") or []:
            if cluster and cluster != "all" and item.get("cluster") != cluster:
                continue
            cls = str(item.get("class_name") or "").lower()
            reasons: list[str] = []
            score = 0.15
            if spec["classes"]:
                if "person" in spec["classes"] and cls == "person":
                    score = 0.48
                    reasons.append("person")
                elif "vehicle" in spec["classes"] and cls in VEHICLE_CLASSES:
                    score = 0.48
                    reasons.append("vehicle")
                elif cls in spec["classes"]:
                    score = 0.48
                    reasons.append(cls)
                else:
                    continue
            else:
                reasons.append("no class constraint")
                score = 0.20
            attrs = item.get("attrs") or {}
            colors = attrs.get("colors") or {}
            if spec["colors"]:
                best_color, best = "", 0.0
                for color in spec["colors"]:
                    value = float(colors.get(color) or 0.0)
                    if value > best:
                        best, best_color = value, color
                score += 0.50 * min(1.0, best * 1.6)
                reasons.append(f"{best_color} {round(best * 100)}%" if best > 0.05 else f"no {spec['colors'][0]} pixels")
            else:
                score += 0.10
            if spec["accessories"]:
                reasons.append(f"{spec['accessories'][0]} unverified")
                score += 0.03
            result = {kk: item.get(kk) for kk in ("track_id", "entity_id", "camera_id", "cluster", "class_name", "lat", "lon", "crop")}
            result.update(
                {
                    "score": round(min(0.99, score), 4),
                    "timestamp": item.get("t"),
                    "t": item.get("t"),
                    "source": "archive",
                    "appearance": "attributes",
                    "match_reasons": reasons,
                    "dominant_colors": attrs.get("dominant") or [],
                }
            )
            ranked.append(result)
        ranked.sort(key=lambda r: (-float(r["score"]), -float(r.get("timestamp") or 0)))
        total = len(ranked)
        payload["results"] = ranked[:k]
        payload["counts"] = {"live": 0, "archive": total, "total": total}
        payload["model"] = self.search_index().get("model")
        return payload

    # ------------------------------------------------------------ track events
    def _connect_events(self) -> sqlite3.Connection:
        if not self.track_events_db.exists():
            raise CliError(f"track-events database missing: {self.track_events_db}", EXIT_ERROR)
        conn = sqlite3.connect(f"file:{self.track_events_db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _event_row(row: sqlite3.Row, *, heavy: bool) -> dict:
        def load(col: str) -> Any:
            raw = row[col]
            if raw is None:
                return None
            try:
                return json.loads(raw)
            except (TypeError, ValueError):
                return raw

        bbox = load("bbox_json")
        siglip = load("siglip_vec_json") if heavy else None
        dino = load("dino_vec_json") if heavy else None
        item: dict[str, Any] = {
            "id": row["id"],
            "cam_id": row["cam_id"],
            "camera_id": row["cam_id"],
            "track_id": row["track_id"],
            "ts": row["ts"],
            "class_name": row["class_name"],
            "bbox": bbox,
            "confidence": row["confidence"],
            "frame_size": load("frame_size_json"),
            "schema": row["schema"],
            "provenance": row["provenance"],
            "recorded_at": row["recorded_at"],
        }
        if heavy:
            item["pose"] = load("pose_json")
            item["vlm_note"] = load("vlm_note_json")
            item["zone_id"] = row["zone_id"]
            item["siglip_vec"] = siglip
            item["dino_vec"] = dino
        else:
            # Light list rows carry vector lengths, never the vectors themselves.
            siglip_raw, dino_raw = row["siglip_vec_json"], row["dino_vec_json"]
            item["siglip_len"] = len(json.loads(siglip_raw)) if siglip_raw else 0
            item["dino_len"] = len(json.loads(dino_raw)) if dino_raw else 0
        return item

    def track_events(
        self,
        camera_id: str | None = None,
        limit: int = 20,
        provenance: str | None = None,
        class_name: str | None = None,
        since: float | None = None,
    ) -> list[dict]:
        conn = self._connect_events()
        try:
            clauses, params = [], []
            if camera_id:
                clauses.append("cam_id = ?")
                params.append(camera_id)
            if provenance:
                clauses.append("provenance = ?")
                params.append(provenance)
            if class_name:
                clauses.append("lower(class_name) = lower(?)")
                params.append(class_name)
            if since is not None:
                clauses.append("ts >= ?")
                params.append(float(since))
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM track_events{where} ORDER BY ts DESC, id DESC LIMIT ?",
                [*params, int(limit)],
            ).fetchall()
            return [self._event_row(row, heavy=False) for row in rows]
        finally:
            conn.close()

    def track_event_show(self, key: str) -> dict:
        conn = self._connect_events()
        try:
            row = None
            if re.fullmatch(r"\d+", key or ""):
                row = conn.execute("SELECT * FROM track_events WHERE id = ?", (int(key),)).fetchone()
            if row is None and ":" in (key or ""):
                cam_id, _, track_id = key.partition(":")
                try:
                    row = conn.execute(
                        "SELECT * FROM track_events WHERE cam_id = ? AND track_id = ? ORDER BY ts DESC LIMIT 1",
                        (cam_id, int(track_id)),
                    ).fetchone()
                except ValueError:
                    row = None
            if row is None:
                raise not_found(f"unknown track event {key}")
            return self._event_row(row, heavy=True)
        finally:
            conn.close()

    def search_events(self, query: str, k: int = 10, camera_id: str | None = None) -> dict:
        spec = parse_text_query(query)
        tokens = [t for t in re.findall(r"[a-z0-9_-]+", (query or "").lower()) if len(t) > 2]
        rows = self.track_events(camera_id=camera_id, limit=1000)
        ranked = []
        for row in rows:
            cls = str(row.get("class_name") or "").lower()
            haystack = f"{cls} {row.get('cam_id')} {row.get('provenance')}".lower()
            class_ok = True
            if spec["classes"]:
                class_ok = ("person" in spec["classes"] and cls == "person") or (
                    "vehicle" in spec["classes"] and cls in VEHICLE_CLASSES
                )
                if not class_ok:
                    continue
            hits = sum(1 for tok in tokens if tok in haystack)
            score = 0.4 + 0.15 * hits + (0.2 if class_ok and spec["classes"] else 0.0)
            reasons = [cls] + [f"matches '{tok}'" for tok in tokens if tok in haystack]
            ranked.append({**row, "score": round(min(0.99, score), 4), "match_reasons": reasons, "source": "track_event"})
        ranked.sort(key=lambda r: (-float(r["score"]), -float(r.get("ts") or 0)))
        return {
            "query": query,
            "cluster": "all",
            "mode": "events",
            "parsed": spec,
            "results": ranked[:k],
            "counts": {"live": 0, "archive": len(ranked), "total": len(ranked)},
            "note": "searched track_events.db by class/camera/provenance text (no colour attributes on events)",
        }

    # ------------------------------------------------------------------- misc
    def sample_frame_path(self, camera_id: str) -> Path:
        cam_dir = self.root / "data" / "samples" / camera_id
        still = cam_dir / "still.jpg"
        if still.exists():
            return still
        frames = sorted(cam_dir.glob("frame_*.jpg")) if cam_dir.exists() else []
        if frames:
            return frames[0]
        raise not_found(f"no cached sample frame for camera {camera_id} (looked in {cam_dir})")

    def stats(self) -> dict:
        cameras = self.cameras()
        clusters = self.clusters()
        replay = self.replay()
        by_country: dict[str, int] = {}
        by_type: dict[str, int] = {}
        by_cluster: dict[str, int] = {}
        for cam in cameras:
            by_country[str(cam.get("country"))] = by_country.get(str(cam.get("country")), 0) + 1
            by_type[str(cam.get("source_kind"))] = by_type.get(str(cam.get("source_kind")), 0) + 1
            by_cluster[str(cam.get("cluster"))] = by_cluster.get(str(cam.get("cluster")), 0) + 1
        status = self.status()
        status_counts: dict[str, int] = {}
        for rec in status.values():
            state = str((rec or {}).get("state") or "unknown")
            status_counts[state] = status_counts.get(state, 0) + 1

        track_events: dict[str, Any] = {"total": 0, "by_provenance": {}, "by_class": {}}
        if self.track_events_db.exists():
            conn = self._connect_events()
            try:
                track_events["total"] = int(conn.execute("SELECT COUNT(*) FROM track_events").fetchone()[0])
                track_events["by_provenance"] = {
                    str(k): int(v) for k, v in conn.execute(
                        "SELECT provenance, COUNT(*) FROM track_events GROUP BY provenance"
                    ).fetchall()
                }
                track_events["by_class"] = {
                    str(k): int(v) for k, v in conn.execute(
                        "SELECT class_name, COUNT(*) FROM track_events GROUP BY class_name"
                    ).fetchall()
                }
                latest = conn.execute("SELECT MAX(ts) FROM track_events").fetchone()[0]
                track_events["latest_ts"] = latest
            finally:
                conn.close()

        search_items = self.search_index().get("items") or []
        search_by_class: dict[str, int] = {}
        for item in search_items:
            search_by_class[str(item.get("class_name"))] = search_by_class.get(str(item.get("class_name")), 0) + 1

        return {
            "catalog": {
                "clusters": len(clusters),
                "cameras_total": len(cameras),
                "cameras_config": sum(1 for c in cameras if c["origin"] == "config"),
                "cameras_global": sum(1 for c in cameras if c["origin"] == "global_catalog"),
                "by_country": dict(sorted(by_country.items())),
                "by_type": dict(sorted(by_type.items())),
                "by_cluster": dict(sorted(by_cluster.items())),
                "global_catalog_fetched_at": self.global_catalog().get("fetched_at"),
            },
            "replay": {
                "tracks": len(replay.get("tracks") or []),
                "entities": len(replay.get("entities") or []),
                "trajectories": len(replay.get("trajectories") or []),
                "stats": replay.get("stats") or {},
            },
            "search_index": {
                "model": self.search_index().get("model"),
                "items": len(search_items),
                "by_class": dict(sorted(search_by_class.items())),
            },
            "track_events": track_events,
            "status": {"cameras_reported": len(status), "by_state": dict(sorted(status_counts.items()))},
        }
