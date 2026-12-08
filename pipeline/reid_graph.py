"""Spatio-temporal cross-camera Re-ID graph and trajectory builder.

Tracks from different cameras are linked only when all of these hold:

1. same cluster and same coarse class group (person vs vehicle);
2. a geodesic distance that a person or vehicle could actually cover;
3. a travel time inside realistic speed bounds (walking 0.2-3.5 m/s, traffic 1-45 m/s);
4. an appearance cosine above the backend's threshold, when a descriptor exists.

Edges are sorted by a transparent score and greedily assigned so every track has at most
one hand-off in and one out. The union of those edges becomes a trajectory with a hand-off
timeline. Nothing here claims identity: the output is a *candidate* corridor, and every
node keeps its original camera, timestamp and provenance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .appearance import cosine_similarity
from .geo import haversine_m

PERSON_CLASSES = {"person", "pedestrian"}
VEHICLE_CLASSES = {"car", "truck", "bus", "motorcycle", "bicycle", "vehicle", "van"}

DEFAULT_GATES = {
    "person": {
        "max_gap_s": 420.0,
        "max_distance_m": 500.0,
        "min_speed": 0.2,
        "max_speed": 3.5,
        "simultaneous_s": 12.0,
        "simultaneous_distance_m": 120.0,
        "appearance": 0.42,
    },
    "vehicle": {
        "max_gap_s": 900.0,
        "max_distance_m": 2600.0,
        "min_speed": 1.0,
        "max_speed": 45.0,
        "simultaneous_s": 4.0,
        "simultaneous_distance_m": 260.0,
        "appearance": 0.35,
    },
}


def class_group(class_name: str) -> str | None:
    cls = (class_name or "").lower()
    if cls in PERSON_CLASSES:
        return "person"
    if cls in VEHICLE_CLASSES:
        return "vehicle"
    return None


@dataclass
class Node:
    track_id: str
    camera_id: str
    cluster: str
    class_name: str
    group: str
    enter_at: float
    exit_at: float
    enter_lat: float
    enter_lon: float
    exit_lat: float
    exit_lon: float
    confidence: float = 0.0
    crop: str = ""
    embedding: list[float] = field(default_factory=list, repr=False)
    source: str = "archive"

    def as_dict(self, camera_name: str | None = None) -> dict:
        return {
            "track_id": self.track_id,
            "camera_id": self.camera_id,
            "camera_name": camera_name or self.camera_id,
            "class_name": self.class_name,
            "lat": round(self.enter_lat, 7),
            "lon": round(self.enter_lon, 7),
            "enter_lat": round(self.enter_lat, 7),
            "enter_lon": round(self.enter_lon, 7),
            "exit_lat": round(self.exit_lat, 7),
            "exit_lon": round(self.exit_lon, 7),
            "enter_at": round(self.enter_at, 3),
            "exit_at": round(self.exit_at, 3),
            "confidence": round(float(self.confidence), 3),
            "crop": self.crop,
            "source": self.source,
        }


def node_from_track(track: dict) -> Node | None:
    group = class_group(track.get("class_name", ""))
    if group is None:
        return None
    enter_lat = float(track.get("lat") or 0.0)
    enter_lon = float(track.get("lon") or 0.0)
    exit_lat = float(track.get("last_lat") or enter_lat)
    exit_lon = float(track.get("last_lon") or enter_lon)
    enter_at = float(track.get("started_at") or 0.0)
    duration = max(0.0, float(track.get("duration") or 0.0))
    return Node(
        track_id=track["id"],
        camera_id=track["camera_id"],
        cluster=track.get("cluster") or "",
        class_name=track.get("class_name") or "",
        group=group,
        enter_at=enter_at,
        exit_at=enter_at + duration,
        enter_lat=enter_lat,
        enter_lon=enter_lon,
        exit_lat=exit_lat,
        exit_lon=exit_lon,
        confidence=float(track.get("confidence") or 0.0),
        crop=track.get("crop") or "",
        embedding=list(track.get("_embedding") or []),
        source=track.get("source") or "archive",
    )


def _plausible(a: Node, b: Node, gates: dict) -> tuple[bool, dict]:
    if a.group != b.group or a.camera_id == b.camera_id or a.cluster != b.cluster:
        return False, {}
    gap = b.enter_at - a.exit_at
    if gap < -5.0 or gap > gates["max_gap_s"]:
        return False, {}
    distance = haversine_m(a.exit_lat, a.exit_lon, b.enter_lat, b.enter_lon)
    if distance > gates["max_distance_m"]:
        return False, {}
    speed = None
    if gap <= gates["simultaneous_s"]:
        if distance > gates["simultaneous_distance_m"]:
            return False, {}
    else:
        speed = distance / gap
        if speed < gates["min_speed"] or speed > gates["max_speed"]:
            return False, {}
    similarity = None
    if a.embedding and b.embedding:
        similarity = cosine_similarity(a.embedding, b.embedding)
        if similarity < gates["appearance"]:
            return False, {}
    return True, {"gap_s": gap, "distance_m": distance, "speed_mps": speed, "similarity": similarity}


def build_edges(nodes: list[Node]) -> list[dict]:
    edges = []
    for i, a in enumerate(nodes):
        gates = DEFAULT_GATES[a.group]
        for j, b in enumerate(nodes):
            if i == j:
                continue
            ok, facts = _plausible(a, b, gates)
            if not ok:
                continue
            similarity = facts["similarity"]
            appearance = similarity if similarity is not None else 0.45
            speed = facts["speed_mps"]
            if speed is None:
                speed_term = 0.72
            else:
                ideal = 1.3 if a.group == "person" else 22.0
                speed_term = math.exp(-abs(math.log(max(speed, 1e-3) / ideal)))
            proximity = math.exp(
                -facts["distance_m"] / (60.0 if a.group == "person" else 600.0)
            )
            score = 0.55 * appearance + 0.20 * speed_term + 0.25 * proximity
            edges.append(
                {
                    "from": a,
                    "to": b,
                    "gap_s": round(facts["gap_s"], 2),
                    "distance_m": round(facts["distance_m"], 1),
                    "speed_mps": round(speed, 2) if speed is not None else None,
                    "appearance_score": round(similarity, 4) if similarity is not None else None,
                    "score": round(min(0.999, score), 4),
                    "match": "appearance+travel-time" if similarity is not None else "travel-time",
                }
            )
    edges.sort(key=lambda e: -e["score"])
    return edges


def _select_edges(edges: list[dict]) -> list[dict]:
    """Greedy one-in/one-out matching that cannot create a cycle."""
    outgoing: dict[str, dict] = {}
    incoming: dict[str, dict] = {}
    chosen: list[dict] = []

    def reaches(start: str, target: str) -> bool:
        seen = set()
        cursor = start
        while cursor in outgoing and cursor not in seen:
            seen.add(cursor)
            cursor = outgoing[cursor]["to"].track_id
            if cursor == target:
                return True
        return False

    for edge in edges:
        a, b = edge["from"].track_id, edge["to"].track_id
        if a in outgoing or b in incoming:
            continue
        if a == b or reaches(b, a):
            continue
        outgoing[a] = edge
        incoming[b] = edge
        chosen.append(edge)
    return chosen


def _trajectory_from_chain(chain: list[dict], camera_names: dict | None) -> dict:
    nodes = [chain[0]["from"], *[edge["to"] for edge in chain]]
    handoffs = []
    for edge, prev, nxt in zip(chain, nodes, nodes[1:]):
        handoffs.append(
            {
                "from_track": prev.track_id,
                "to_track": nxt.track_id,
                "from_camera": prev.camera_id,
                "from_camera_name": (camera_names or {}).get(prev.camera_id, prev.camera_id),
                "to_camera": nxt.camera_id,
                "to_camera_name": (camera_names or {}).get(nxt.camera_id, nxt.camera_id),
                "gap_s": edge["gap_s"],
                "distance_m": edge["distance_m"],
                "speed_mps": edge["speed_mps"],
                "appearance_score": edge["appearance_score"],
                "score": edge["score"],
                "match": edge["match"],
            }
        )
    coordinates = []
    for node in nodes:
        coordinates.append([round(node.enter_lon, 7), round(node.enter_lat, 7)])
        if (node.exit_lat, node.exit_lon) != (node.enter_lat, node.enter_lon):
            coordinates.append([round(node.exit_lon, 7), round(node.exit_lat, 7)])
    distance = sum(
        haversine_m(
            nodes[i].exit_lat,
            nodes[i].exit_lon,
            nodes[i + 1].enter_lat,
            nodes[i + 1].enter_lon,
        )
        for i in range(len(handoffs))
    )
    travel = max(0.0, nodes[-1].enter_at - nodes[0].exit_at)
    overlap = any(h["gap_s"] <= 0 for h in handoffs)
    appearance_scores = [h["appearance_score"] for h in handoffs if h["appearance_score"] is not None]
    return {
        "entity_id": "",
        "trajectory_id": "",
        "track_ids": [n.track_id for n in nodes],
        "cameras": [n.camera_id for n in nodes],
        "cluster": nodes[0].cluster,
        "class_name": nodes[0].class_name if len({n.class_name for n in nodes}) == 1 else "mixed",
        "source": "archive" if all(n.source == "archive" for n in nodes) else "live",
        "label": "ARCHIVE" if all(n.source == "archive" for n in nodes) else "LIVE",
        "nodes": [n.as_dict((camera_names or {}).get(n.camera_id)) for n in nodes],
        "coordinates": coordinates,
        "handoffs": handoffs,
        "distance_m": round(distance, 1),
        "travel_s": round(travel, 2),
        "mean_speed_mps": (
            round(distance / travel, 2)
            if travel > 0 and distance > 0 and not overlap
            else None
        ),
        "overlap": overlap,
        "score": round(sum(h["score"] for h in handoffs) / len(handoffs), 4) if handoffs else 0.0,
        "appearance": (
            "descriptor" if len(appearance_scores) == len(handoffs) else "partial"
        )
        if appearance_scores
        else "unavailable",
        "match": "appearance+travel-time" if appearance_scores else "travel-time",
    }


def build_trajectories(
    tracks: list[dict],
    *,
    cluster: str | None = None,
    camera_names: dict | None = None,
    min_nodes: int = 2,
) -> list[dict]:
    """Turn flat tracks into multi-camera trajectories with a hand-off timeline."""
    nodes = [node_from_track(t) for t in tracks]
    nodes = [n for n in nodes if n and (cluster in (None, "all") or n.cluster == cluster)]
    edges = _select_edges(build_edges(nodes))

    outgoing = {e["from"].track_id: e for e in edges}
    incoming = {e["to"].track_id: e for e in edges}
    starts = [e["from"] for e in edges if e["from"].track_id not in incoming]
    trajectories = []
    used: set[str] = set()
    for start in starts:
        chain = []
        cursor = start.track_id
        while cursor in outgoing and cursor not in used:
            used.add(cursor)
            edge = outgoing[cursor]
            chain.append(edge)
            cursor = edge["to"].track_id
        if len(chain) + 1 < max(2, min_nodes):
            continue
        used.add(cursor)
        trajectories.append(_trajectory_from_chain(chain, camera_names))

    trajectories.sort(key=lambda t: (-len(t["track_ids"]), -float(t["score"])))
    for i, trajectory in enumerate(trajectories, 1):
        trajectory["entity_id"] = f"T{i:03d}"
        trajectory["trajectory_id"] = f"traj:{trajectory['cluster']}:{trajectory['track_ids'][0]}"
    return trajectories


def link_live_tracks(
    live_tracks: list[dict],
    *,
    camera_names: dict | None = None,
    max_distance_m: float = 220.0,
    max_gap_s: float = 15.0,
    limit: int = 12,
) -> list[dict]:
    """Proximity-only live trajectories.

    Live frames are not embedded on the CPU path, so these links carry **no appearance
    claim**. They exist to show simultaneous live continuity in adjacent fields and are
    labelled ``travel-time`` in the UI.
    """
    nodes = [node_from_track(t) for t in live_tracks]
    nodes = [n for n in nodes if n]
    pairs = []
    for i, a in enumerate(nodes):
        for b in nodes[i + 1 :]:
            if a.camera_id == b.camera_id or a.group != b.group or a.cluster != b.cluster:
                continue
            distance = haversine_m(a.enter_lat, a.enter_lon, b.enter_lat, b.enter_lon)
            if distance > max_distance_m:
                continue
            gap = abs(b.enter_at - a.enter_at)
            if gap > max_gap_s:
                continue
            score = (1.0 / (1.0 + distance / 120.0)) * math.exp(-gap / 30.0)
            pairs.append((score, a, b, distance, gap))
    pairs.sort(key=lambda p: -p[0])
    used: set[str] = set()
    trajectories = []
    for score, a, b, distance, gap in pairs:
        if a.track_id in used or b.track_id in used:
            continue
        used.update({a.track_id, b.track_id})
        first, second = (a, b) if a.enter_at <= b.enter_at else (b, a)
        handoff = {
            "from_track": first.track_id,
            "to_track": second.track_id,
            "from_camera": first.camera_id,
            "from_camera_name": (camera_names or {}).get(first.camera_id, first.camera_id),
            "to_camera": second.camera_id,
            "to_camera_name": (camera_names or {}).get(second.camera_id, second.camera_id),
            "gap_s": round(gap, 2),
            "distance_m": round(distance, 1),
            "speed_mps": None,
            "appearance_score": None,
            "score": round(score, 4),
            "match": "travel-time",
        }
        trajectories.append(
            {
                "entity_id": f"L{len(trajectories) + 1:03d}",
                "trajectory_id": f"live:{first.track_id}|{second.track_id}",
                "track_ids": [first.track_id, second.track_id],
                "cameras": [first.camera_id, second.camera_id],
                "cluster": first.cluster,
                "class_name": first.class_name,
                "source": "live",
                "label": "LIVE",
                "nodes": [
                    first.as_dict((camera_names or {}).get(first.camera_id)),
                    second.as_dict((camera_names or {}).get(second.camera_id)),
                ],
                "coordinates": [
                    [round(first.enter_lon, 7), round(first.enter_lat, 7)],
                    [round(second.enter_lon, 7), round(second.enter_lat, 7)],
                ],
                "handoffs": [handoff],
                "distance_m": round(distance, 1),
                "travel_s": round(gap, 2),
                "mean_speed_mps": None,
                "score": round(score, 4),
                "appearance": "unavailable",
                "match": "travel-time",
                "matched_at": max(first.enter_at, second.enter_at),
            }
        )
        if len(trajectories) >= limit:
            break
    return trajectories


class TravelTimeGraph:
    """Small facade used by tests and tools."""

    def __init__(self, tracks: list[dict], camera_names: dict | None = None):
        self.camera_names = camera_names or {}
        self.nodes = [n for n in (node_from_track(t) for t in tracks) if n]
        self.edges = _select_edges(build_edges(self.nodes))

    def trajectories(self) -> list[dict]:
        tracks = [
            {
                "id": n.track_id,
                "camera_id": n.camera_id,
                "cluster": n.cluster,
                "class_name": n.class_name,
                "started_at": n.enter_at,
                "duration": max(0.0, n.exit_at - n.enter_at),
                "lat": n.enter_lat,
                "lon": n.enter_lon,
                "last_lat": n.exit_lat,
                "last_lon": n.exit_lon,
                "confidence": n.confidence,
                "crop": n.crop,
                "source": n.source,
                "_embedding": n.embedding,
            }
            for n in self.nodes
        ]
        return build_trajectories(tracks, camera_names=self.camera_names)
