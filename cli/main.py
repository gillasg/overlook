"""Overlook command line interface.

Natural-language friendly entry point over the same data the web radar uses:

    overlook cameras --city Tokyo
    overlook cameras show shinjuku-oguard
    overlook cameras add-rtsp --name Gate --url rtsp://... --lat 33.79 --lon -117.89
    overlook clusters
    overlook search red car near Times Square
    overlook snapshot --cluster shinjuku
    overlook snapshot camera shinjuku-oguard --out frame.jpg
    overlook detect shinjuku-oguard
    overlook track shinjuku-oguard:42
    overlook tripwires list
    overlook tripwires add --name Gate watch --type dwell --threshold 20 --camera shinjuku-oguard
    overlook tripwires delete crowd-surge
    overlook events list --provenance real
    overlook events show 307
    overlook watch --max-polls 5 --interval 2
    overlook stats
    overlook gpu-batch            # dry-run plan, refused without --confirm
    overlook gpu-batch --confirm  # the only path that can start a GPU burst

Read commands work against the running service when it is up and degrade
honestly to the on-disk catalog (``config/`` + ``data/``) when it is stopped.
Use ``--offline`` to force the catalog, ``--require-api`` to refuse to fall
back, ``--json`` anywhere for machine output, ``--api-url`` /
``OVERLOOK_API_URL`` to point at another service, and ``--root PATH`` /
``OVERLOOK_ROOT`` when the repo checkout is not the working directory.

Exit codes: 0 ok, 1 error, 2 usage, 3 service unavailable, 4 not found,
5 refused (GPU batch without ``--confirm``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .api import ApiClient, ApiError, ApiUnavailable
from .catalog import Catalog, _country_match
from .errors import (
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_SERVICE_UNAVAILABLE,
    CliError,
    not_found,
    service_unavailable,
    usage,
)
from .render import emit, emit_error, emit_json, fmt_ts, kv, table

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_API_URL = "http://127.0.0.1:8085"  # matches ~/.config/systemd/user/overlook.service

# Mirrors pipeline/gpu_burst.DEFAULT_CAMS (imported lazily when available).
_FALLBACK_GPU_CAMS = [
    "shinjuku-kabukicho-cross",
    "shinjuku-oguard",
    "shibuya-center-gai-arch",
    "shibuya-abc-mart",
    "ts-dot-053e8995",
]


def _default_api_url() -> str:
    return (
        os.environ.get("OVERLOOK_API_URL")
        or os.environ.get("SAMARITAN_API_URL")
        or DEFAULT_API_URL
    )


def find_root(explicit: str | None) -> Path:
    """Locate the repo root (the directory holding ``config/clusters.json``)."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_root = os.environ.get("OVERLOOK_ROOT")
    if env_root:
        candidates.append(Path(env_root).expanduser())
    cwd = Path.cwd()
    candidates.extend([cwd, *cwd.parents])
    candidates.append(PACKAGE_ROOT)
    for cand in candidates:
        if (cand / "config" / "clusters.json").exists():
            return cand
    return candidates[0]


def _make_api_client(args: argparse.Namespace) -> ApiClient:
    return ApiClient(args.api_url, timeout=args.timeout)


class Context:
    """Resolved source (api vs offline catalog) for one invocation."""

    def __init__(
        self,
        args: argparse.Namespace,
        api_client_factory: Callable[[argparse.Namespace], Any] | None = None,
    ):
        self.args = args
        self._factory = api_client_factory or _make_api_client
        self._client: Any = None
        self._catalog: Catalog | None = None
        self.source: str | None = None  # "api" | "catalog"
        self.service: str = "not-contacted"  # up | down | not-contacted
        self._source_resolved = False

    @property
    def root(self) -> Path:
        return find_root(getattr(self.args, "root", None))

    def catalog(self) -> Catalog:
        if self._catalog is None:
            self._catalog = Catalog(self.root)
        return self._catalog

    def client(self) -> Any:
        if self._client is None:
            self._client = self._factory(self.args)
        return self._client

    def resolve(self) -> str:
        if self._source_resolved:
            return self.source or "catalog"
        self._source_resolved = True
        if getattr(self.args, "offline", False):
            self.source = "catalog"
            self.service = "not-contacted"
            return "catalog"
        client = self.client()
        try:
            up = client.ping()
        except Exception:  # noqa: BLE001 - a raising fake/transport means down
            up = False
        if up:
            self.source = "api"
            self.service = "up"
            return "api"
        self.service = "down"
        if getattr(self.args, "require_api", False):
            raise service_unavailable(
                f"service unreachable at {self.args.api_url} "
                "(start it with: systemctl --user start overlook, or "
                ".venv/bin/python -m uvicorn server.app:app --port 8085)"
            )
        self.source = "catalog"
        print(
            f"note: service at {self.args.api_url} is unreachable; using offline catalog at {self.root}",
            file=sys.stderr,
        )
        return "catalog"

    def resolve_api(self, what: str) -> Any:
        """Force the API source (for capabilities with no offline equivalent)."""
        client = self.client()
        try:
            up = client.ping()
        except Exception:  # noqa: BLE001
            up = False
        self.service = "up" if up else "down"
        if not up:
            raise service_unavailable(
                f"{what} needs the running service at {self.args.api_url}, which is unreachable"
            )
        self.source = "api"
        self._source_resolved = True
        return client

    def api_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            return self.client().get(path, params=params)
        except ApiUnavailable as exc:
            raise service_unavailable(str(exc)) from exc
        except ApiError as exc:
            if exc.status == 404:
                raise not_found(exc.detail) from exc
            raise CliError(f"service error {exc.status}: {exc.detail}") from exc

    def api_post(self, path: str, payload: dict[str, Any]) -> Any:
        try:
            return self.client().post(path, payload)
        except ApiUnavailable as exc:
            raise service_unavailable(str(exc)) from exc
        except ApiError as exc:
            raise CliError(f"service error {exc.status}: {exc.detail}") from exc

    def api_delete(self, path: str) -> Any:
        try:
            return self.client().delete(path)
        except ApiUnavailable as exc:
            raise service_unavailable(str(exc)) from exc
        except ApiError as exc:
            if exc.status == 404:
                raise not_found(exc.detail) from exc
            raise CliError(f"service error {exc.status}: {exc.detail}") from exc

    def payload_base(self) -> dict[str, Any]:
        return {
            "source": "api" if self.source == "api" else "offline-catalog",
            "service": self.service,
            "api_url": self.args.api_url,
        }


# --------------------------------------------------------------------- helpers


def _filter_cameras(items: list[dict], args: argparse.Namespace) -> list[dict]:
    out = items
    if getattr(args, "city", None):
        q = args.city.lower()
        out = [c for c in out if q in str(c.get("city") or "").lower()]
    if getattr(args, "country", None):
        out = [c for c in out if _country_match(c.get("country"), args.country)]
    if getattr(args, "cluster", None):
        out = [c for c in out if c.get("cluster") == args.cluster]
    cam_type = getattr(args, "type", None) or getattr(args, "kind", None)
    if cam_type:
        q = cam_type.lower()
        out = [c for c in out if q == str(c.get("source_kind") or "").lower() or q in str(c.get("source_kind") or "").lower()]
    if getattr(args, "operator", None):
        q = args.operator.lower()
        out = [c for c in out if q in str(c.get("operator") or "").lower()]
    if getattr(args, "origin", None):
        out = [c for c in out if c.get("origin") == args.origin]
    if getattr(args, "verified_only", False):
        out = [c for c in out if c.get("feed_verified_live")]
    if getattr(args, "online_only", False):
        out = [c for c in out if c.get("online")]
    return out


def _apply_limit(items: list, limit: int | None) -> list:
    return items[:limit] if limit else items


def _enrich_api_cameras(ctx: Context, items: list[dict]) -> list[dict]:
    by_cluster: dict[str, dict] = {}
    try:
        data = ctx.api_get("/api/clusters")
        for meta in data.get("clusters") or []:
            by_cluster[meta.get("id")] = meta
    except CliError:
        by_cluster = {}
    out = []
    for cam in items:
        item = dict(cam)
        meta = by_cluster.get(item.get("cluster")) or {}
        if meta.get("country") and not item.get("country"):
            item["country"] = meta["country"]
        item.setdefault("origin", "api")
        out.append(item)
    return out


def _camera_table(items: list[dict]) -> str:
    if not items:
        return "No cameras match."
    rows = [
        [
            c.get("id"),
            c.get("name"),
            c.get("city"),
            c.get("country"),
            c.get("cluster"),
            c.get("source_kind") or c.get("source_label"),
            c.get("resolution"),
            c.get("feed_state") or ("online" if c.get("online") else "-"),
        ]
        for c in items
    ]
    return table(["ID", "NAME", "CITY", "CC", "CLUSTER", "TYPE", "RES", "STATE"], rows)


def _show_camera_human(cam: dict) -> str:
    pairs = [
        ("id", cam.get("id")),
        ("name", cam.get("name")),
        ("operator", cam.get("operator")),
        ("cluster", f"{cam.get('cluster')} ({cam.get('cluster_name') or '-'})"),
        ("city", cam.get("city")),
        ("country", cam.get("country")),
        ("lat,lon", f"{cam.get('lat')}, {cam.get('lon')}"),
        ("heading/fov", f"{cam.get('heading_deg')}deg / {cam.get('fov_deg')}deg"),
        ("type", cam.get("source_kind") or cam.get("source_label")),
        ("resolution", cam.get("resolution")),
        ("fps", cam.get("fps")),
        ("tier", cam.get("tier")),
        ("verified live", cam.get("feed_verified_live")),
        ("online", cam.get("online")),
        ("feed state", cam.get("feed_state")),
        ("provenance", cam.get("provenance")),
        ("source url", cam.get("source_url")),
        ("origin", cam.get("origin")),
    ]
    return kv(pairs)


def _search_rows(results: list[dict]) -> list[list[Any]]:
    rows = []
    for r in results:
        reasons = r.get("match_reasons") or []
        if isinstance(reasons, list):
            reason = ", ".join(str(x) for x in reasons)
        else:
            reason = str(reasons)
        rows.append(
            [
                f"{float(r.get('score') or 0):.3f}" if r.get("score") is not None else "-",
                r.get("track_id") or r.get("id"),
                r.get("camera_id") or r.get("cam_id"),
                r.get("cluster"),
                r.get("class_name"),
                r.get("source") or r.get("provenance"),
                reason,
            ]
        )
    return rows


def _search_human(payload: dict) -> str:
    results = payload.get("results") or []
    head = f"{len(results)} result(s) for {payload.get('query')!r}"
    if payload.get("note"):
        head += f"\nnote: {payload['note']}"
    if not results:
        return head + "\nNo results."
    return head + "\n" + table(
        ["SCORE", "TRACK", "CAMERA", "CLUSTER", "CLASS", "SOURCE", "WHY"],
        _search_rows(results),
    )


def _light_event(item: dict, *, heavy: bool = False) -> dict:
    out = dict(item)
    if not heavy:
        for key in ("pose", "siglip_vec", "dino_vec"):
            if key in out:
                vec = out.pop(key)
                if isinstance(vec, list):
                    out[f"{key}_len" if key != "pose" else "pose_len"] = len(vec)
    return out


def _event_rows(items: list[dict]) -> list[list[Any]]:
    return [
        [
            e.get("id"),
            fmt_ts(e.get("ts")),
            e.get("camera_id") or e.get("cam_id"),
            e.get("track_id"),
            e.get("class_name"),
            e.get("provenance"),
            f"{float(e['confidence']):.2f}" if e.get("confidence") is not None else "-",
        ]
        for e in items
    ]


def _event_table(items: list[dict]) -> str:
    if not items:
        return "No events."
    return table(["ID", "TS (UTC)", "CAMERA", "TRACK", "CLASS", "PROVENANCE", "CONF"], _event_rows(items))


# --------------------------------------------------------------------- cameras


def _cameras_list(ctx: Context, args: argparse.Namespace) -> int:
    if ctx.resolve() == "api":
        data = ctx.api_get("/api/cameras")
        items = _enrich_api_cameras(ctx, data.get("cameras") or [])
    else:
        items = ctx.catalog().cameras()
    matched = _filter_cameras(items, args)
    limited = _apply_limit(matched, args.limit)
    payload = {**ctx.payload_base(), "cameras": limited, "count": len(limited), "total": len(matched)}
    emit(args, payload, lambda: _camera_table(limited) + f"\n{len(limited)} of {len(matched)} cameras")
    return EXIT_OK


def _camera_show(ctx: Context, args: argparse.Namespace, camera_id: str) -> int:
    if ctx.resolve() == "api":
        cam = ctx.api_get(f"/api/cameras/{camera_id}")
        cam = _enrich_api_cameras(ctx, [cam])[0]
    else:
        cam = ctx.catalog().camera(camera_id)
    emit(args, {**ctx.payload_base(), **cam}, lambda: _show_camera_human(cam))
    return EXIT_OK


def _camera_timeline(ctx: Context, args: argparse.Namespace, camera_id: str) -> int:
    if ctx.resolve() == "api":
        data = ctx.api_get(f"/api/cameras/{camera_id}/timeline", {"limit": args.limit or 120})
    else:
        data = ctx.catalog().camera_timeline(camera_id, limit=args.limit or 0)
    payload = {**ctx.payload_base(), **data}
    tracks = data.get("tracks") or []

    def human() -> str:
        if not tracks:
            return f"No timeline tracks for {camera_id}."
        rows = [
            [t.get("track_id") or t.get("id"), fmt_ts(t.get("started_at") or t.get("ts")), t.get("class_name"), t.get("source")]
            for t in tracks
        ]
        return table(["TRACK", "STARTED (UTC)", "CLASS", "SOURCE"], rows)

    emit(args, payload, human)
    return EXIT_OK


def _camera_add_rtsp(ctx: Context, args: argparse.Namespace) -> int:
    if not args.url:
        raise usage("cameras add-rtsp requires --url rtsp://... (plus --lat and --lon)")
    if args.lat is None or args.lon is None:
        raise usage("cameras add-rtsp requires --lat and --lon")
    ctx.resolve_api("adding an RTSP camera")
    cam = ctx.api_post(
        "/api/byo",
        {
            "name": args.name or "My camera",
            "url": args.url,
            "lat": args.lat,
            "lon": args.lon,
            "heading_deg": args.heading if args.heading is not None else 0.0,
        },
    )
    payload = {**ctx.payload_base(), **cam}
    emit(
        args,
        payload,
        lambda: kv(
            [
                ("id", cam.get("id")),
                ("name", cam.get("name")),
                ("url", cam.get("url")),
                ("lat,lon", f"{cam.get('lat')}, {cam.get('lon')}"),
                ("status", cam.get("status_label") or cam.get("status")),
                ("note", "registered in the running service; the server never connects. "
                 "Point your local pipeline at it to ingest."),
            ]
        ),
    )
    return EXIT_OK


def cmd_cameras(ctx: Context, args: argparse.Namespace) -> int:
    action = (args.camera_action or "").lower() or None
    rest = args.camera_id
    if action in ("add-rtsp", "rtsp"):
        return _camera_add_rtsp(ctx, args)
    if action == "show" or action == "get":
        if not rest:
            raise usage("cameras show requires a CAMERA_ID (see: overlook cameras list --city Tokyo)")
        return _camera_show(ctx, args, rest)
    if action == "timeline":
        if not rest:
            raise usage("cameras timeline requires a CAMERA_ID")
        return _camera_timeline(ctx, args, rest)
    if action in ("list", "query", None):
        return _cameras_list(ctx, args)
    # Shorthand: `overlook cameras <camera-id>` shows that camera.
    if rest:
        raise usage(f"unexpected argument {rest!r}; did you mean 'cameras show {action}'?")
    return _camera_show(ctx, args, action)


# -------------------------------------------------------------------- clusters


def _clusters_list(ctx: Context, args: argparse.Namespace) -> int:
    if ctx.resolve() == "api":
        data = ctx.api_get("/api/clusters")
        # /api/clusters/{id} is not needed; enrich counts are already present.
        items = []
        for meta in data.get("clusters") or []:
            items.append({**meta, "origin": "api"})
    else:
        items = ctx.catalog().clusters()
    cities = args.city.lower() if args.city else None
    if cities:
        items = [c for c in items if cities in str(c.get("city") or "").lower()]
    if args.country:
        items = [c for c in items if _country_match(c.get("country"), args.country)]
    limited = _apply_limit(items, args.limit)
    payload = {**ctx.payload_base(), "clusters": limited, "count": len(limited), "total": len(items)}
    if args.json:
        emit_json(payload)
    else:
        if limited:
            rows = [
                [c.get("id"), c.get("name"), c.get("city"), c.get("country"), c.get("camera_count"), c.get("origin")]
                for c in limited
            ]
            print(table(["ID", "NAME", "CITY", "CC", "CAMERAS", "ORIGIN"], rows))
        else:
            print("No clusters match.")
        print(f"{len(limited)} of {len(items)} clusters")
    return EXIT_OK


def _cluster_show(ctx: Context, args: argparse.Namespace, cluster_id: str) -> int:
    if ctx.resolve() == "api":
        data = ctx.api_get(f"/api/clusters/{cluster_id}")
    else:
        meta = ctx.catalog().cluster_meta().get(cluster_id)
        if not meta:
            raise not_found(f"unknown cluster {cluster_id}")
        cams = [c for c in ctx.catalog().cameras() if c.get("cluster") == cluster_id]
        data = {
            **meta,
            "cameras": [
                {
                    "id": c["id"],
                    "name": c.get("name"),
                    "city": c.get("city"),
                    "country": c.get("country"),
                    "source_kind": c.get("source_kind"),
                    "lat": c.get("lat"),
                    "lon": c.get("lon"),
                }
                for c in cams
            ],
        }
    payload = {**ctx.payload_base(), **data}
    cams = data.get("cameras") or []

    def human() -> str:
        lines = [
            kv(
                [
                    ("id", data.get("id")),
                    ("name", data.get("name")),
                    ("city", data.get("city")),
                    ("country", data.get("country")),
                    ("cameras", data.get("camera_count") or len(cams)),
                    ("center", (data.get("center") or {})),
                    ("description", data.get("description")),
                ]
            )
        ]
        if cams:
            lines.append(
                table(
                    ["CAMERA", "NAME", "TYPE"],
                    [[c.get("id"), c.get("name"), c.get("source_kind") or c.get("source_label")] for c in cams],
                )
            )
        return "\n".join(lines)

    emit(args, payload, human)
    return EXIT_OK


def cmd_clusters(ctx: Context, args: argparse.Namespace) -> int:
    action = (args.cluster_action or "").lower() or None
    if action == "show":
        if not args.cluster_id:
            raise usage("clusters show requires a CLUSTER_ID")
        return _cluster_show(ctx, args, args.cluster_id)
    if action in ("list", None):
        return _clusters_list(ctx, args)
    if args.cluster_id:
        raise usage(f"unexpected argument {args.cluster_id!r}; did you mean 'clusters show {action}'?")
    return _cluster_show(ctx, args, action)


# ---------------------------------------------------------------------- search


def cmd_search(ctx: Context, args: argparse.Namespace) -> int:
    query = " ".join(args.query).strip()
    if not query:
        raise usage("search requires a query, e.g. overlook search red car")
    if ctx.resolve() == "api" and not getattr(args, "events", False):
        data = ctx.api_get(
            "/api/search",
            {
                "q": query,
                "cluster": args.cluster,
                "k": args.k,
                "mode": args.mode,
                "window": args.window,
                "sort": args.sort,
            },
        )
        payload = {**ctx.payload_base(), **data}
        payload.setdefault("source", "api")
    elif getattr(args, "events", False):
        payload = {**ctx.payload_base(), **ctx.catalog().search_events(query, k=args.k, camera_id=args.camera)}
    else:
        payload = {
            **ctx.payload_base(),
            **ctx.catalog().search_text(query, cluster=args.cluster, k=args.k, mode=args.mode),
        }
    emit(args, payload, lambda: _search_human(payload))
    return EXIT_OK


# -------------------------------------------------------------------- snapshot


def cmd_snapshot(ctx: Context, args: argparse.Namespace) -> int:
    # Camera frame form: `snapshot camera <id>` or `snapshot --camera <id>`.
    camera_id = args.snapshot_camera_id or args.camera
    if (args.snapshot_action or "").lower() == "camera" and not camera_id:
        raise usage("snapshot camera requires a CAMERA_ID")
    if camera_id:
        return _snapshot_frame(ctx, args, camera_id)

    if ctx.resolve() == "api":
        data = ctx.api_get(
            "/api/tracks",
            {"cluster": args.cluster, "active_only": "true" if args.active_only else "false"},
        )
        tracks = data.get("tracks") or []
        payload = {**ctx.payload_base(), **data}
    else:
        data = ctx.catalog().snapshot(args.cluster, active_only=args.active_only)
        tracks = data.get("tracks") or []
        payload = {**ctx.payload_base(), **data}
    limited = _apply_limit(tracks, args.limit)
    payload = {**payload, "tracks": limited, "count": len(limited), "total": len(tracks)}

    def human() -> str:
        stats = payload.get("stats") or {}
        lines = [
            f"snapshot cluster={payload.get('cluster')} mode={payload.get('mode')}",
            kv(
                [
                    ("active", stats.get("active")),
                    ("persons", stats.get("persons")),
                    ("vehicles", stats.get("vehicles")),
                    ("entities", stats.get("entities")),
                    ("trajectories", stats.get("trajectories")),
                    ("total", stats.get("total")),
                ]
            ),
        ]
        if payload.get("note"):
            lines.append(f"note: {payload['note']}")
        if limited:
            rows = [
                [
                    t.get("id"),
                    t.get("camera_id"),
                    t.get("class_name"),
                    f"{float(t['confidence']):.2f}" if t.get("confidence") is not None else "-",
                    "yes" if t.get("active") else "no",
                    t.get("label") or t.get("source"),
                ]
                for t in limited
            ]
            lines.append(table(["TRACK", "CAMERA", "CLASS", "CONF", "ACTIVE", "SOURCE"], rows))
        else:
            lines.append("No tracks in snapshot.")
        return "\n".join(lines)

    emit(args, payload, human)
    return EXIT_OK


def _snapshot_frame(ctx: Context, args: argparse.Namespace, camera_id: str) -> int:
    params: dict[str, Any] = {}
    if args.index is not None:
        params["index"] = args.index
    if args.annotate:
        params["annotate"] = "true"
    if ctx.resolve() == "api":
        try:
            raw, content_type = ctx.client().get_bytes(f"/api/cameras/{camera_id}/frame", params=params)
        except ApiUnavailable as exc:
            raise service_unavailable(str(exc)) from exc
        except ApiError as exc:
            if exc.status == 404:
                raise not_found(exc.detail) from exc
            raise CliError(f"service error {exc.status}: {exc.detail}") from exc
        meta = {
            "camera_id": camera_id,
            "content_type": content_type,
            "bytes": len(raw),
            "url": f"/api/cameras/{camera_id}/frame",
        }
    else:
        path = ctx.catalog().sample_frame_path(camera_id)
        raw = path.read_bytes()
        meta = {
            "camera_id": camera_id,
            "content_type": "image/jpeg",
            "bytes": len(raw),
            "path": str(path),
        }
    payload = {**ctx.payload_base(), **meta, "saved_to": None}
    if args.out == "-":
        if args.json:
            raise usage("snapshot --out - writes JPEG bytes to stdout and cannot combine with --json")
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
        return EXIT_OK
    if args.out:
        out_path = Path(args.out)
        out_path.write_bytes(raw)
        payload["saved_to"] = str(out_path)
        emit(
            args,
            payload,
            lambda: kv(
                [
                    ("camera", camera_id),
                    ("saved to", str(out_path)),
                    ("bytes", len(raw)),
                    ("type", content_type),
                ]
            ),
        )
        return EXIT_OK
    emit(
        args,
        payload,
        lambda: kv(
            [
                ("camera", camera_id),
                ("bytes", meta["bytes"]),
                ("type", meta["content_type"]),
                ("source path", meta.get("path")),
                ("hint", "pass --out PATH to save the JPEG, or --out - to stream it"),
            ]
        ),
    )
    return EXIT_OK


# --------------------------------------------------------------------- detect

def _detection_rows(items: list[dict]) -> list[list[Any]]:
    return [
        [
            d.get("track_id") or d.get("id"),
            d.get("class_name"),
            f"{float(d['confidence']):.2f}" if d.get("confidence") is not None else "-",
            d.get("source") or "-",
            f"{float(d['age_s']):.0f}s" if d.get("age_s") is not None else "-",
            fmt_ts(d.get("started_at")) if d.get("started_at") is not None else "-",
        ]
        for d in items
    ]


def cmd_detect(ctx: Context, args: argparse.Namespace) -> int:
    camera_id = args.camera_id
    if not camera_id:
        raise usage("detect requires a CAMERA_ID (see: overlook cameras --city Tokyo)")
    if ctx.resolve() == "api":
        data = ctx.api_get(f"/api/cameras/{camera_id}/telemetry")
        detections = data.get("detections") or []
        payload = {**ctx.payload_base(), **data, "detections": detections, "count": len(detections)}
    else:
        cam = ctx.catalog().camera(camera_id)
        timeline = ctx.catalog().camera_timeline(camera_id, limit=args.limit or 50)
        detections = [
            {
                "track_id": item.get("track_id"),
                "class_name": item.get("class_name"),
                "confidence": item.get("confidence"),
                "source": "archive",
                "started_at": item.get("started_at"),
            }
            for item in (timeline.get("tracks") or [])
        ]
        payload = {
            **ctx.payload_base(),
            "camera": cam,
            "detections": detections,
            "count": len(detections),
            "note": "offline catalog: archive detections from processed tracks only; "
            "live detection needs the running service",
        }

    def human() -> str:
        cam = payload.get("camera") or {}
        telemetry = payload.get("telemetry") or {}
        lines = [
            kv(
                [
                    ("camera", cam.get("name") or camera_id),
                    ("id", cam.get("id") or camera_id),
                    ("status", cam.get("status_label") or ("online" if cam.get("online") else "-")),
                    ("resolution", telemetry.get("resolution") or cam.get("resolution")),
                    ("frame source", telemetry.get("frame_source")),
                    ("detections", len(detections)),
                ]
            )
        ]
        if payload.get("note"):
            lines.append(f"note: {payload['note']}")
        if detections:
            lines.append(
                table(
                    ["TRACK", "CLASS", "CONF", "SOURCE", "AGE", "STARTED (UTC)"],
                    _detection_rows(detections),
                )
            )
        else:
            lines.append("No detections in frame right now.")
        return "\n".join(lines)

    emit(args, payload, human)
    return EXIT_OK


# ---------------------------------------------------------------------- track


def cmd_track(ctx: Context, args: argparse.Namespace) -> int:
    track_id = args.track_id
    if not track_id:
        raise usage("track requires a TRACK_ID (see: overlook snapshot --cluster shinjuku)")
    if ctx.resolve() == "api":
        detail = ctx.api_get(f"/api/tracks/{track_id}")
        payload = {**ctx.payload_base(), **detail}
    else:
        match = next((t for t in ctx.catalog().replay_tracks() if str(t.get("id")) == track_id), None)
        if match is None:
            raise not_found(f"unknown track {track_id}")
        payload = {**ctx.payload_base(), **match}

    def human() -> str:
        path = payload.get("path") or []
        lines = [
            kv(
                [
                    ("track", payload.get("id")),
                    ("camera", payload.get("camera_name") or payload.get("camera_id")),
                    ("class", payload.get("class_name")),
                    ("confidence", payload.get("confidence")),
                    ("source", payload.get("source") or "archive"),
                    ("entity", payload.get("entity_id")),
                    ("duration", payload.get("duration")),
                    ("seen", fmt_ts(payload.get("started_at") or payload.get("timestamp"))),
                ]
            )
        ]
        if path:
            lines.append(
                table(
                    ["CAMERA", "ENTERED (UTC)", "CONF"],
                    [
                        [
                            p.get("camera_name") or p.get("camera_id"),
                            fmt_ts(p.get("started_at") or p.get("enter_t")),
                            f"{float(p['confidence']):.2f}" if p.get("confidence") is not None else "-",
                        ]
                        for p in path
                    ],
                )
            )
        return "\n".join(lines)

    emit(args, payload, human)
    return EXIT_OK


# ------------------------------------------------------------------ tripwires


def _tripwire_rows(rules: list[dict]) -> list[list[Any]]:
    return [
        [
            r.get("id"),
            r.get("name"),
            r.get("type"),
            "on" if r.get("enabled") else "off",
            r.get("class_name") or "any",
            r.get("camera_id") or "all",
            r.get("query") or (r.get("threshold") if r.get("type") != "query_match" else "-"),
        ]
        for r in rules
    ]


def cmd_tripwires(ctx: Context, args: argparse.Namespace) -> int:
    action = (args.tripwire_action or "list").lower()
    if action not in ("list", "ls", "add", "delete", "rm", "remove") and args.tripwire_id is None:
        # Shorthand: `overlook tripwires crowd-surge` deletes that rule.
        args.tripwire_id = args.tripwire_action
        action = "delete"
    if action in ("list", "ls"):
        ctx.resolve_api("listing tripwires")
        data = ctx.api_get("/api/alerts")
        rules = data.get("rules") or []
        payload = {
            **ctx.payload_base(),
            "rules": rules,
            "count": len(rules),
            "armed": sum(1 for r in rules if r.get("enabled")),
            "events": data.get("events") or [],
        }

        def human() -> str:
            if not rules:
                return "No tripwires."
            return table(
                ["ID", "NAME", "TYPE", "ON", "CLASS", "CAMERA", "MATCH"],
                _tripwire_rows(rules),
            ) + f"\n{payload['armed']} of {len(rules)} armed"

        emit(args, payload, human)
        return EXIT_OK

    if action == "add":
        if args.type == "query_match" and not args.query:
            raise usage("tripwires add --type query_match requires --query")
        ctx.resolve_api("adding a tripwire")
        rule = ctx.api_post(
            "/api/alerts",
            {
                "name": args.name,
                "type": args.type,
                "threshold": args.threshold,
                "class_name": args.class_name,
                "camera_id": args.camera,
                "query": args.query,
                "cooldown_s": args.cooldown,
            },
        )
        payload = {**ctx.payload_base(), **rule}
        emit(
            args,
            payload,
            lambda: kv(
                [
                    ("id", rule.get("id")),
                    ("name", rule.get("name")),
                    ("type", rule.get("type")),
                    ("enabled", rule.get("enabled")),
                    ("class", rule.get("class_name")),
                    ("camera", rule.get("camera_id")),
                    ("threshold", rule.get("threshold")),
                    ("query", rule.get("query")),
                ]
            ),
        )
        return EXIT_OK

    if action in ("delete", "rm", "remove"):
        rule_id = args.tripwire_id
        if not rule_id:
            raise usage("tripwires delete requires a RULE_ID (see: overlook tripwires list)")
        ctx.resolve_api("deleting a tripwire")
        result = ctx.api_delete(f"/api/alerts/{rule_id}")
        payload = {**ctx.payload_base(), "deleted": rule_id, **result}
        emit(args, payload, lambda: f"deleted tripwire {rule_id}")
        return EXIT_OK

    raise usage(f"unknown tripwires action {action!r}; use list, add or delete")


# ---------------------------------------------------------------------- events


def _fetch_track_events(ctx: Context, args: argparse.Namespace, limit: int) -> list[dict]:
    if ctx.resolve() == "api":
        fetch = min(1000, max(limit, limit * 5)) if (args.provenance or getattr(args, "class_name", None) or args.since) else limit
        data = ctx.api_get("/api/track-events", {"camera_id": args.camera, "limit": fetch})
        items = [_light_event(e) for e in (data.get("events") or [])]
        if args.provenance:
            items = [e for e in items if e.get("provenance") == args.provenance]
        cls = getattr(args, "class_name", None)
        if cls:
            items = [e for e in items if str(e.get("class_name") or "").lower() == cls.lower()]
        if args.since is not None:
            items = [e for e in items if float(e.get("ts") or 0) >= float(args.since)]
        return items[:limit]
    if args.since is not None and args.since < 0:
        raise usage("--since must be a unix timestamp >= 0")
    return ctx.catalog().track_events(
        camera_id=args.camera,
        limit=limit,
        provenance=args.provenance,
        class_name=getattr(args, "class_name", None),
        since=args.since,
    )


def _events_list(ctx: Context, args: argparse.Namespace) -> int:
    items = _fetch_track_events(ctx, args, args.limit)
    payload = {**ctx.payload_base(), "events": items, "count": len(items)}
    emit(args, payload, lambda: _event_table(items))
    return EXIT_OK


def _events_show(ctx: Context, args: argparse.Namespace, key: str) -> int:
    if ctx.resolve() == "api":
        data = ctx.api_get("/api/track-events", {"camera_id": args.camera, "limit": 1000})
        match = None
        for item in data.get("events") or []:
            composite = f"{item.get('cam_id') or item.get('camera_id')}:{item.get('track_id')}"
            if str(item.get("id")) == key or composite == key:
                match = item
                break
        if match is None:
            raise not_found(f"unknown track event {key}")
        event = match
    else:
        event = ctx.catalog().track_event_show(key)
    payload = {**ctx.payload_base(), **event}

    def human() -> str:
        lines = [
            kv(
                [
                    ("id", event.get("id")),
                    ("camera", event.get("camera_id") or event.get("cam_id")),
                    ("track", event.get("track_id")),
                    ("ts (UTC)", fmt_ts(event.get("ts"))),
                    ("class", event.get("class_name")),
                    ("confidence", event.get("confidence")),
                    ("provenance", event.get("provenance")),
                    ("bbox", event.get("bbox")),
                    ("frame size", event.get("frame_size")),
                    ("schema", event.get("schema")),
                ]
            )
        ]
        for name in ("siglip_vec", "dino_vec", "pose"):
            vec = event.get(name)
            if isinstance(vec, list):
                lines.append(f"{name}: {len(vec)} values")
        if event.get("vlm_note"):
            lines.append(f"vlm_note: {json.dumps(event['vlm_note'], default=str)[:300]}")
        return "\n".join(lines)

    emit(args, payload, human)
    return EXIT_OK


def _events_alerts(ctx: Context, args: argparse.Namespace) -> int:
    if ctx.args.offline:
        raise service_unavailable(
            "alert events are held in memory by the running service; "
            "drop --offline or start the service (track events still work offline via 'events list')"
        )
    client = ctx.resolve_api("alert events")
    try:
        data = client.get("/api/alerts/events", params={"limit": args.limit})
    except ApiUnavailable as exc:
        raise service_unavailable(str(exc)) from exc
    except ApiError as exc:
        raise CliError(f"service error {exc.status}: {exc.detail}") from exc
    events = data.get("events") or []
    payload = {**ctx.payload_base(), "events": events, "count": len(events)}

    def human() -> str:
        if not events:
            return "No alert events."
        keys = ["id", "ts", "rule_id", "camera_id", "type", "message"]
        headers = [k.upper() for k in keys]
        rows = [[e.get(k) if k != "ts" else fmt_ts(e.get("ts")) for k in keys] for e in events]
        return table(headers, rows)

    emit(args, payload, human)
    return EXIT_OK


def cmd_events(ctx: Context, args: argparse.Namespace) -> int:
    action = (args.events_action or "list").lower()
    if action == "show":
        if not args.event_id:
            raise usage("events show requires an EVENT_ID")
        return _events_show(ctx, args, args.event_id)
    if action == "alerts":
        return _events_alerts(ctx, args)
    if action == "list":
        if args.event_id:
            raise usage("events list does not take an EVENT_ID; use 'events show <id>'")
        return _events_list(ctx, args)
    # Shorthand: `overlook events <id>` shows that event.
    if args.event_id:
        raise usage(f"unexpected argument {args.event_id!r}; did you mean 'events show {action}'?")
    return _events_show(ctx, args, action)


# ----------------------------------------------------------------------- watch


def _watch_fetch(ctx: Context, args: argparse.Namespace, kind: str) -> list[dict]:
    if kind == "alerts":
        client = ctx.resolve_api("watching alerts")
        try:
            data = client.get("/api/alerts/events", params={"limit": args.limit})
        except ApiUnavailable as exc:
            raise service_unavailable(str(exc)) from exc
        except ApiError as exc:
            raise CliError(f"service error {exc.status}: {exc.detail}") from exc
        return data.get("events") or []
    if kind == "tracks":
        if ctx.resolve() == "api":
            data = ctx.api_get("/api/tracks", {"cluster": args.cluster, "active_only": "false"})
            return _apply_limit(data.get("tracks") or [], args.limit)
        return _apply_limit(ctx.catalog().snapshot(args.cluster).get("tracks") or [], args.limit)
    # Default: track events.
    if ctx.resolve() == "api":
        data = ctx.api_get("/api/track-events", {"camera_id": getattr(args, "watch_camera", None), "limit": args.limit})
        items = [_light_event(e) for e in (data.get("events") or [])]
        if getattr(args, "provenance", None):
            items = [e for e in items if e.get("provenance") == args.provenance]
        if getattr(args, "class_name", None):
            items = [e for e in items if str(e.get("class_name") or "").lower() == args.class_name.lower()]
        return items
    return ctx.catalog().track_events(
        camera_id=getattr(args, "watch_camera", None),
        limit=args.limit,
        provenance=getattr(args, "provenance", None),
        class_name=getattr(args, "class_name", None),
    )


def _watch_key(kind: str, item: dict) -> str:
    if kind == "events":
        if item.get("id") is not None:
            return f"id:{item['id']}"
        return f"ev:{item.get('cam_id') or item.get('camera_id')}:{item.get('track_id')}:{item.get('ts')}"
    return f"id:{item.get('id')}"


def _watch_line(kind: str, item: dict) -> str:
    if kind == "events":
        conf = item.get("confidence")
        return (
            f"{fmt_ts(item.get('ts'))}  {item.get('camera_id') or item.get('cam_id')}  "
            f"{item.get('class_name')}  track={item.get('track_id')}  "
            f"{item.get('provenance')}  conf={float(conf):.2f}" if conf is not None else
            f"{fmt_ts(item.get('ts'))}  {item.get('camera_id') or item.get('cam_id')}  {item.get('class_name')}"
        )
    if kind == "tracks":
        return (
            f"{item.get('id')}  {item.get('camera_id')}  {item.get('class_name')}  "
            f"{'active' if item.get('active') else 'idle'}  {item.get('label') or item.get('source')}"
        )
    return json.dumps(item, sort_keys=True, default=str)[:220]


def cmd_watch(ctx: Context, args: argparse.Namespace) -> int:
    if args.interval < 0:
        raise usage("--interval must be >= 0 seconds")
    if args.max_polls is not None and args.max_polls < 1:
        raise usage("--max-polls must be >= 1")
    if args.watch_timeout is not None and args.watch_timeout < 0:
        raise usage("--timeout must be >= 0 seconds")
    kind = "alerts" if args.alerts else "tracks" if args.tracks else "events"
    if kind == "alerts" and getattr(args, "offline", False):
        raise service_unavailable("watching alerts needs the running service; drop --offline")
    seen: set[str] = set()
    emitted = 0
    polls = 0
    started = time.monotonic()
    try:
        while True:
            items = _watch_fetch(ctx, args, kind)
            polls += 1
            for item in items:
                key = _watch_key(kind, item)
                if key in seen:
                    continue
                seen.add(key)
                emitted += 1
                if args.json:
                    print(json.dumps(item, sort_keys=True, default=str))
                else:
                    print(_watch_line(kind, item), flush=True)
            if args.max_polls is not None and polls >= args.max_polls:
                break
            if (
                args.watch_timeout is not None
                and args.watch_timeout > 0
                and (time.monotonic() - started) >= args.watch_timeout
            ):
                break
            if args.interval > 0:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("watch stopped (Ctrl-C)", file=sys.stderr)
        return EXIT_OK
    print(f"watch complete: {polls} poll(s), {emitted} item(s)", file=sys.stderr)
    return EXIT_OK


# ----------------------------------------------------------------------- stats


def _stats_human(payload: dict) -> str:
    lines: list[str] = []
    if payload.get("health"):
        lines.append("service")
        lines.append(
            kv(
                [
                    ("ok", payload["health"].get("ok")),
                    ("cameras", payload["health"].get("cameras")),
                    ("clusters", payload["health"].get("clusters")),
                    ("tracks", payload["health"].get("tracks")),
                    ("mode", payload["health"].get("mode")),
                ]
            )
        )
    if payload.get("stats"):
        lines.append("tracks")
        lines.append(kv(sorted((payload["stats"] or {}).items())))
    if payload.get("catalog"):
        cat = payload["catalog"]
        lines.append("catalog")
        lines.append(
            kv(
                [
                    ("clusters", cat.get("clusters")),
                    ("cameras_total", cat.get("cameras_total")),
                    ("cameras_config", cat.get("cameras_config")),
                    ("cameras_global", cat.get("cameras_global")),
                    ("by_country", json.dumps(cat.get("by_country") or {})),
                    ("by_type", json.dumps(cat.get("by_type") or {})),
                    ("global_catalog_at", fmt_ts(cat.get("global_catalog_fetched_at"))),
                ]
            )
        )
    if payload.get("replay"):
        rep = payload["replay"]
        lines.append("replay")
        lines.append(
            kv(
                [
                    ("tracks", rep.get("tracks")),
                    ("entities", rep.get("entities")),
                    ("trajectories", rep.get("trajectories")),
                ]
            )
        )
    if payload.get("track_events"):
        tev = payload["track_events"]
        lines.append("track events")
        lines.append(
            kv(
                [
                    ("total", tev.get("total")),
                    ("by_provenance", json.dumps(tev.get("by_provenance") or {})),
                    ("by_class", json.dumps(tev.get("by_class") or {})),
                    ("latest (UTC)", fmt_ts(tev.get("latest_ts"))),
                ]
            )
        )
    if payload.get("search_index"):
        si = payload["search_index"]
        lines.append("search index")
        lines.append(kv([("model", si.get("model")), ("items", si.get("items")), ("by_class", json.dumps(si.get("by_class") or {}))]))
    lines.append(f"source: {payload.get('source')}  service: {payload.get('service')}")
    return "\n".join(lines)


def cmd_stats(ctx: Context, args: argparse.Namespace) -> int:
    if ctx.resolve() == "api":
        data = ctx.api_get("/api/stats")
        payload = {**ctx.payload_base(), **data}
    else:
        payload = {**ctx.payload_base(), **ctx.catalog().stats()}
    emit(args, payload, lambda: _stats_human(payload))
    return EXIT_OK


def cmd_health(ctx: Context, args: argparse.Namespace) -> int:
    if getattr(args, "offline", False):
        try:
            stats = ctx.catalog().stats()
        except CliError as exc:
            raise CliError(f"catalog health check failed: {exc.message}", exc.code) from exc
        payload = {
            **ctx.payload_base(),
            "ok": True,
            "service": "offline",
            "catalog": stats["catalog"],
        }
        emit(args, payload, lambda: _stats_human({**payload, "catalog": stats["catalog"]}))
        return EXIT_OK
    client = ctx.client()
    try:
        up = client.ping()
        health = client.get("/api/health") if up else None
    except ApiError as exc:
        raise CliError(f"service error {exc.status}: {exc.detail}") from exc
    except ApiUnavailable:
        up, health = False, None
    if up:
        ctx.source, ctx.service = "api", "up"
        payload = {**ctx.payload_base(), **(health or {})}
        emit(args, payload, lambda: _stats_human({"source": "api", "service": "up", "health": payload}))
        return EXIT_OK
    detail: dict[str, Any] = {"api_url": args.api_url, "catalog": None}
    try:
        detail["catalog"] = ctx.catalog().stats()["catalog"]
    except CliError as exc:
        detail["catalog_error"] = exc.message
    payload = {**ctx.payload_base(), "ok": False, "service": "down", **detail}
    payload["source"] = "none"
    message = f"service unreachable at {args.api_url}"
    if getattr(args, "require_api", False):
        raise service_unavailable(message)
    if args.json:
        emit_json(payload)
    else:
        print(f"service: down ({args.api_url})")
        if detail.get("catalog"):
            cat = detail["catalog"]
            print(
                kv(
                    [
                        ("catalog clusters", cat.get("clusters")),
                        ("catalog cameras", cat.get("cameras_total")),
                        ("hint", "read commands still work offline; start the service for live data"),
                    ]
                )
            )
        else:
            print(f"error: {message}; catalog_error: {detail.get('catalog_error')}", file=sys.stderr)
    return EXIT_SERVICE_UNAVAILABLE


# ------------------------------------------------------------------- gpu-batch


def _gpu_default_cams() -> list[str]:
    try:
        from pipeline.gpu_burst import DEFAULT_CAMS

        return list(DEFAULT_CAMS)
    except Exception:  # noqa: BLE001 - installed CLI without the repo pipeline
        return list(_FALLBACK_GPU_CAMS)


def _gpu_default_account() -> str:
    try:
        from pipeline.gpu_burst import allowed_account

        return allowed_account()
    except Exception:  # noqa: BLE001
        return (os.environ.get("OVERLOOK_GPU_ACCOUNT") or os.environ.get("GPU_ACCOUNT") or "default").strip()


def build_gpu_plan(
    account: str | None = None,
    gpu: str = "L4",
    cams: list[str] | None = None,
    max_frames: int = 3,
    skip_qwen: bool = False,
) -> dict[str, Any]:
    """The dry-run plan shown before (and gating) any GPU burst."""
    chosen = list(cams) if cams else _gpu_default_cams()
    frames = len(chosen) * int(max_frames)
    return {
        "action": "gpu-batch",
        "dry_run": True,
        "confirm": False,
        "account": account or _gpu_default_account(),
        "gpu_requested": gpu,
        "cams": chosen,
        "max_frames": int(max_frames),
        "skip_qwen": bool(skip_qwen),
        "estimated_frames": frames,
        "estimated_sessions": 1,
        "endpoint": "POST /api/gpu/run-batch",
        "cost": {
            "unit": "Colab compute units (CU)",
            "rate_cu_per_hour": None,
            "estimated_cu": None,
            "note": (
                "Billed only while the single on-demand session runs; the runner stops the "
                "session and verifies 'Active assignments: 0' twice. The CU/hour rate is "
                "quoted by Colab at session creation and is not known to this CLI, so no "
                "price is fabricated here."
            ),
        },
        "passive_burn_until_confirm": "0 CU by construction (explicit --confirm POST only)",
        "refused_without_confirm": True,
    }


def _gpu_human(plan: dict) -> str:
    lines = [
        "GPU batch plan (dry-run — nothing has been started)",
        kv(
            [
                ("account", plan.get("account")),
                ("gpu", plan.get("gpu_requested")),
                ("cameras", ", ".join(plan.get("cams") or [])),
                ("max frames/camera", plan.get("max_frames")),
                ("estimated frames", plan.get("estimated_frames")),
                ("skip-qwen", plan.get("skip_qwen")),
                ("endpoint", plan.get("endpoint")),
                ("cost", plan["cost"]["note"]),
                ("passive burn", plan.get("passive_burn_until_confirm")),
            ]
        ),
    ]
    return "\n".join(lines)


def cmd_gpu_batch(ctx: Context, args: argparse.Namespace) -> int:
    action = (getattr(args, "gpu_action", None) or "").lower()
    if action == "status":
        client = ctx.resolve_api("gpu status")
        try:
            data = client.get("/api/gpu/status")
        except ApiUnavailable as exc:
            raise service_unavailable(str(exc)) from exc
        except ApiError as exc:
            raise CliError(f"service error {exc.status}: {exc.detail}") from exc
        payload = {**ctx.payload_base(), **data}

        def human() -> str:
            current = payload.get("current") or {}
            return kv(
                [
                    ("running", payload.get("running")),
                    ("run_id", current.get("run_id")),
                    ("account", payload.get("allowed_account")),
                    ("passive burn", payload.get("passive_burn_cu") or payload.get("passive_gpu_burn")),
                    ("last result", json.dumps(payload.get("last_result"), default=str)[:300]),
                ]
            )

        emit(args, payload, human)
        return EXIT_OK

    cams: list[str] | None = None
    if args.cams:
        cams = [c.strip() for c in args.cams.split(",") if c.strip()]
    plan = build_gpu_plan(
        account=args.account,
        gpu=args.gpu,
        cams=cams,
        max_frames=args.max_frames,
        skip_qwen=args.skip_qwen,
    )

    if args.dry_run and not args.confirm:
        emit(args, plan, lambda: _gpu_human(plan))
        return EXIT_OK
    if args.dry_run and args.confirm:
        plan = {**plan, "note": "--dry-run wins over --confirm; nothing started"}
        emit(args, plan, lambda: _gpu_human(plan) + "\nnote: --dry-run wins over --confirm; nothing started")
        return EXIT_OK
    if not args.confirm:
        emit(args, plan, lambda: _gpu_human(plan))
        print(
            "error: refused: re-run with --confirm to start the GPU batch (passive burn stays 0 CU)",
            file=sys.stderr,
        )
        return EXIT_REFUSED

    # Confirmed: the service is the only path allowed to allocate a GPU.
    client = ctx.resolve_api("starting a GPU batch")
    body: dict[str, Any] = {
        "confirm": True,
        "gpu": args.gpu,
        "max_frames": args.max_frames,
        "skip_qwen": args.skip_qwen,
    }
    if args.account:
        body["account"] = args.account
    if cams:
        body["cams"] = cams
    try:
        data = client.post("/api/gpu/run-batch", body)
    except ApiUnavailable as exc:
        raise service_unavailable(str(exc)) from exc
    except ApiError as exc:
        raise CliError(f"service error {exc.status}: {exc.detail}") from exc
    payload = {**ctx.payload_base(), "dry_run": False, "confirm": True, **data}
    emit(
        args,
        payload,
        lambda: kv(
            [
                ("run_id", payload.get("run_id")),
                ("status", payload.get("status")),
                ("gpu", payload.get("gpu_requested")),
                ("note", payload.get("note")),
            ]
        ),
    )
    return EXIT_OK


# ---------------------------------------------------------------------- parser


def _add_common(
    parser: argparse.ArgumentParser, *, defaults: bool, timeout_alias: bool = False
) -> None:
    kw: dict[str, Any] = {} if defaults else {"default": argparse.SUPPRESS}
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit machine-readable JSON instead of human tables",
        **kw,
    )
    parser.add_argument(
        "--api-url",
        default=_default_api_url() if defaults else argparse.SUPPRESS,
        metavar="URL",
        help=f"service base URL (default {DEFAULT_API_URL}, env OVERLOOK_API_URL)",
    )
    parser.add_argument(
        "--root",
        default=None if defaults else argparse.SUPPRESS,
        metavar="PATH",
        help="repo root holding config/clusters.json (default: search upward, env OVERLOOK_ROOT)",
    )
    # --api-timeout is the per-request timeout. The top-level parser also
    # accepts --timeout as an alias; the watch subcommand owns --timeout as
    # its bounded-follow limit, so subparsers only take --api-timeout.
    timeout_options = ["--timeout", "--api-timeout"] if timeout_alias else ["--api-timeout"]
    parser.add_argument(
        *timeout_options,
        dest="timeout",
        type=float,
        default=5.0 if defaults else argparse.SUPPRESS,
        metavar="SECONDS",
        help="per-request API timeout (default 5)",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--offline",
        action="store_true",
        help="force the on-disk catalog; never call the service",
        **kw,
    )
    group.add_argument(
        "--require-api",
        action="store_true",
        help="fail with exit 3 instead of falling back to the catalog when the service is down",
        **kw,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="overlook",
        description="Overlook CCTV spatial engine CLI: cameras, clusters, search, snapshots, events, watch, stats and gated GPU batches.",
        epilog=(
            "examples:\n"
            "  overlook cameras --city Tokyo --type youtube_hls\n"
            "  overlook cameras show shinjuku-oguard\n"
            "  overlook clusters show finland_helsinki\n"
            "  overlook search red car\n"
            "  overlook snapshot camera shinjuku-oguard --out frame.jpg\n"
            "  overlook detect shinjuku-oguard\n"
            "  overlook track shinjuku-oguard:42\n"
            "  overlook tripwires list\n"
            "  overlook tripwires add --name Gate watch --type dwell --threshold 20 --camera shinjuku-oguard\n"
            "  overlook cameras add-rtsp --name Gate --url rtsp://user:pass@192.168.1.20:554/s1 --lat 33.79 --lon -117.89\n"
            "  overlook events list --provenance real --limit 5\n"
            "  overlook watch --events --max-polls 3 --interval 2\n"
            "  overlook stats --json\n"
            "  overlook gpu-batch            (dry-run plan; exit 5, nothing started)\n"
            "  overlook gpu-batch --confirm  (starts one on-demand GPU burst via the service)\n"
            "exit codes: 0 ok | 1 error | 2 usage | 3 service unavailable | 4 not found | 5 refused (no --confirm)\n"
            "env: OVERLOOK_API_URL, OVERLOOK_ROOT"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version="overlook 0.1.0")
    _add_common(parser, defaults=True, timeout_alias=True)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def subparser(name: str, help_text: str, **kw: Any) -> argparse.ArgumentParser:
        kw.setdefault("description", help_text)
        p = sub.add_parser(name, help=help_text, **kw)
        _add_common(p, defaults=False)
        return p

    # cameras
    p = subparser(
        "cameras",
        "List, show and query cameras by city, country, cluster or type (also: cameras list|show|timeline)",
        description="Cameras: list/query with --city/--country/--cluster/--type filters, or show one camera.\n"
        "  overlook cameras --city Tokyo\n"
        "  overlook cameras list --country FI --type digitraffic_jpeg\n"
        "  overlook cameras show shinjuku-oguard\n"
        "  overlook cameras shinjuku-oguard        (shorthand for show)\n"
        "  overlook cameras timeline shinjuku-oguard",
    )
    p.add_argument("camera_action", nargs="?", help="'list', 'query', 'show', 'timeline', or a camera id (shorthand for show)")
    p.add_argument("camera_id", nargs="?", help="camera id for show/timeline")
    p.add_argument("--city", help="filter by city (case-insensitive substring, e.g. Tokyo)")
    p.add_argument("--country", help="filter by country ISO code or name (JP, US, FI, 'Japan')")
    p.add_argument("--cluster", help="filter by cluster id (e.g. shinjuku, finland_helsinki)")
    p.add_argument("--type", "--kind", dest="type", help="filter by source type (youtube_hls, nyc_dot_jpeg, caltrans_hls, digitraffic_jpeg, ...)")
    p.add_argument("--operator", help="filter by operator substring")
    p.add_argument(
        "--origin",
        choices=["config", "global_catalog"],
        help="only cameras from this catalog origin (forces --offline)",
    )
    p.add_argument("--verified-only", action="store_true", help="only live-verified feeds")
    p.add_argument("--online-only", action="store_true", help="only cameras reported online")
    p.add_argument("--limit", type=int, default=0, metavar="N", help="max rows (default 0 = all)")
    p.add_argument("--name", help="add-rtsp: camera name (default 'My camera')")
    p.add_argument("--url", help="add-rtsp: rtsp:// or rtsps:// URL of a camera you own")
    p.add_argument("--lat", type=float, default=None, help="add-rtsp: latitude")
    p.add_argument("--lon", type=float, default=None, help="add-rtsp: longitude")
    p.add_argument("--heading", type=float, default=0.0, help="add-rtsp: heading in degrees (default 0)")

    # clusters
    p = subparser(
        "clusters",
        "List clusters/cities, or show one cluster with its cameras",
        description="Clusters: `overlook clusters`, `overlook clusters show shinjuku`, or `overlook clusters shinjuku`.",
    )
    p.add_argument("cluster_action", nargs="?", help="'list', 'show', or a cluster id (shorthand for show)")
    p.add_argument("cluster_id", nargs="?", help="cluster id for show")
    p.add_argument("--city", help="filter by city substring")
    p.add_argument("--country", help="filter by country ISO code or name")
    p.add_argument("--limit", type=int, default=0, metavar="N", help="max rows (default 0 = all)")

    # search
    p = sub.add_parser(
        "search",
        aliases=["find"],
        help="plain-English search over archive crops ('find' alias)",
        description="Search parsed in plain English, e.g. `overlook search red car` or `overlook search person with backpack`. "
        "Offline this ranks the search index by measured colour/class attributes; add --events to search track events instead.",
    )
    _add_common(p, defaults=False)
    p.add_argument("query", nargs="+", help="natural-language query words (quotes optional)")
    p.add_argument("--cluster", help="restrict to a cluster id")
    p.add_argument("--camera", help="with --events: restrict to one camera")
    p.add_argument("--k", type=int, default=10, metavar="N", help="max results (default 10)")
    p.add_argument("--mode", choices=["all", "live", "historical"], default="all", help="API search mode (offline live returns no live results, with a note)")
    p.add_argument("--window", choices=["5m", "1h", "24h", "all"], default="all", help="API search time window")
    p.add_argument("--sort", choices=["relevance", "live", "recent"], default="relevance", help="API result ordering")
    p.add_argument("--events", action="store_true", help="search track events (class/camera text) instead of archive crops")

    # snapshot
    p = sub.add_parser(
        "snapshot",
        aliases=["snap"],
        help="radar snapshot of tracks, or one camera frame ('snap' alias)",
        description="Snapshot: track snapshot for a cluster, or a single camera JPEG.\n"
        "  overlook snapshot --cluster shinjuku\n"
        "  overlook snapshot camera shinjuku-oguard --out frame.jpg\n"
        "  overlook snapshot --camera shinjuku-oguard --out -   (stream JPEG bytes)",
    )
    _add_common(p, defaults=False)
    p.add_argument("snapshot_action", nargs="?", help="'camera' to fetch one camera frame")
    p.add_argument("snapshot_camera_id", nargs="?", help="camera id when action is 'camera'")
    p.add_argument("--camera", help="camera id for a frame snapshot (long form of `snapshot camera <id>`)")
    p.add_argument("--cluster", help="track snapshot cluster (default all clusters)")
    p.add_argument("--active-only", action="store_true", help="only currently active tracks")
    p.add_argument("--limit", type=int, default=0, metavar="N", help="max track rows (0 = all)")
    p.add_argument("--index", type=int, default=None, metavar="N", help="cached frame index (API frame)")
    p.add_argument("--annotate", action="store_true", help="burn detections/telemetry into the JPEG (API frame)")
    p.add_argument("--out", metavar="PATH", help="save the JPEG here ('-' streams bytes to stdout; human mode only)")

    # detect
    p = subparser(
        "detect",
        "Read current detections on one camera (live telemetry via the service)",
        description="Detect: one-shot detection read for a camera.\n"
        "  overlook detect shinjuku-oguard\n"
        "  overlook detect shinjuku-oguard --json\n"
        "With the service up this reads /api/cameras/<id>/telemetry (live detections). "
        "Offline it falls back to archive sightings from the processed catalog and says so.",
    )
    p.add_argument("camera_id", help="camera id")
    p.add_argument("--limit", type=int, default=50, metavar="N", help="offline: max archive sightings (default 50)")

    # track
    p = subparser(
        "track",
        "Show one track: camera, confidence and cross-camera handoff path",
        description="Track: one track by id, with its camera and handoff path.\n"
        "  overlook track shinjuku-oguard:42\n"
        "  overlook track shinjuku-oguard:42 --json",
    )
    p.add_argument("track_id", help="track id (e.g. camera-id:track)")

    # tripwires
    p = subparser(
        "tripwires",
        "List, add or delete standing tripwires (service alert rules)",
        description="Tripwires are the service's standing alert rules; they fire on live detections only.\n"
        "  overlook tripwires list\n"
        "  overlook tripwires add --name Gate watch --type dwell --threshold 20 --camera shinjuku-oguard\n"
        "  overlook tripwires add --name Taxi watch --type query_match --query 'yellow cab'\n"
        "  overlook tripwires delete crowd-surge\n"
        "  overlook tripwires list --json",
    )
    p.add_argument("tripwire_action", nargs="?", help="'list' (default), 'add', 'delete', or a rule id (shorthand for delete)")
    p.add_argument("tripwire_id", nargs="?", help="rule id for delete")
    p.add_argument("--name", default="CLI tripwire", help="rule name (add)")
    p.add_argument("--type", choices=["crowd_threshold", "query_match", "dwell"], default="crowd_threshold", help="rule type (add)")
    p.add_argument("--threshold", type=int, default=3, metavar="N", help="count/seconds threshold (add; default 3)")
    p.add_argument("--class", dest="class_name", default="any", help="class filter: any, person, vehicle (add)")
    p.add_argument("--camera", default="all", help="camera id or 'all' (add)")
    p.add_argument("--query", help="description to match (add, required for query_match)")
    p.add_argument("--cooldown", type=int, default=30, metavar="S", help="cooldown seconds (add; default 30)")

    # events
    p = subparser(
        "events",
        "List/show track events, or list service alert events",
        description="Events (track events by default):\n"
        "  overlook events list --provenance real --limit 5\n"
        "  overlook events show 307\n"
        "  overlook events alerts",
    )
    p.add_argument("events_action", nargs="?", help="'list' (default), 'show', 'alerts', or an event id (shorthand for show)")
    p.add_argument("event_id", nargs="?", help="event id (or cam_id:track_id) for show")
    p.add_argument("--camera", help="restrict to one camera")
    p.add_argument("--limit", type=int, default=20, metavar="N", help="max events (default 20)")
    p.add_argument("--provenance", choices=["real", "mock", "detector-only"], help="filter by provenance")
    p.add_argument("--class", dest="class_name", help="filter by class name (person, car, ...)")
    p.add_argument("--since", type=float, default=None, metavar="TS", help="only events at/after this unix timestamp")

    # watch
    p = subparser(
        "watch",
        "Follow events/tracks/alerts with bounded polling (Ctrl-C stops)",
        description="Watch polls and prints only new items. Bounds: --max-polls and/or --timeout; without either it follows until Ctrl-C.\n"
        "  overlook watch --max-polls 3 --interval 2\n"
        "  overlook watch --tracks --cluster shinjuku --timeout 30\n"
        "  overlook watch --alerts --json   (JSON Lines)",
    )
    src = p.add_mutually_exclusive_group()
    src.add_argument("--events", action="store_true", help="watch track events (default)")
    src.add_argument("--tracks", action="store_true", help="watch radar track snapshots")
    src.add_argument("--alerts", action="store_true", help="watch alert events (service only)")
    p.add_argument("--camera", dest="watch_camera", help="restrict events to one camera")
    p.add_argument("--cluster", help="restrict tracks to a cluster")
    p.add_argument("--provenance", choices=["real", "mock", "detector-only"], help="events: filter by provenance")
    p.add_argument("--class", dest="class_name", help="events: filter by class name")
    p.add_argument("--limit", type=int, default=20, metavar="N", help="items fetched per poll (default 20)")
    p.add_argument("--interval", type=float, default=2.0, metavar="SECONDS", help="seconds between polls (default 2, 0 = no sleep)")
    p.add_argument("--max-polls", type=int, default=None, metavar="N", help="stop after N polls (bounded)")
    p.add_argument("--timeout", dest="watch_timeout", type=float, default=None, metavar="SECONDS", help="stop after this many seconds (bounded; per-request timeout is --api-timeout)")

    # stats / health
    p = subparser(
        "stats",
        "Catalog/service statistics (counts by city, type, provenance...)",
        description="Stats: service stats when the service is up, offline catalog/replay/event counts when it is down.",
    )
    p = subparser(
        "health",
        "Service health (exit 3 when the service is down; catalog counts still shown)",
        description="Health: exit 0 when the service answers /api/health, exit 3 when it is unreachable (catalog counts shown, honest degradation).",
    )

    # gpu-batch
    p = subparser(
        "gpu-batch",
        "Plan (default dry-run) or explicitly confirm an on-demand GPU burst",
        description="GPU batch: without --confirm this only prints the plan + cost note and exits 5 (nothing is started, passive burn 0 CU). "
        "With --confirm it POSTs one burst to the running service. `gpu-batch status` reads burst status.\n"
        "  overlook gpu-batch\n"
        "  overlook gpu-batch --dry-run --gpu T4 --cams ts-dot-053e8995 --max-frames 3\n"
        "  overlook gpu-batch --confirm",
    )
    p.add_argument("gpu_action", nargs="?", help="'status' to read burst status")
    p.add_argument("--account", help="Colab account (default: the service-allowed account)")
    p.add_argument("--gpu", choices=["L4", "T4"], default="L4", help="GPU type (default L4)")
    p.add_argument("--cams", metavar="ID,ID", help="comma-separated camera ids (default: runner defaults)")
    p.add_argument("--max-frames", type=int, default=3, metavar="N", help="frames per camera (default 3)")
    p.add_argument("--skip-qwen", action="store_true", help="skip the VLM note step")
    p.add_argument("--dry-run", action="store_true", help="print the plan and exit 0 without starting anything")
    p.add_argument("--confirm", action="store_true", help="actually start the burst via the service (the only GPU path)")

    return parser


_HANDLERS: dict[str, Callable[[Context, argparse.Namespace], int]] = {
    "cameras": cmd_cameras,
    "clusters": cmd_clusters,
    "search": cmd_search,
    "find": cmd_search,
    "snapshot": cmd_snapshot,
    "snap": cmd_snapshot,
    "detect": cmd_detect,
    "track": cmd_track,
    "tripwires": cmd_tripwires,
    "events": cmd_events,
    "watch": cmd_watch,
    "stats": cmd_stats,
    "health": cmd_health,
    "gpu-batch": cmd_gpu_batch,
}


def main(
    argv: list[str] | None = None,
    *,
    api_client_factory: Callable[[argparse.Namespace], Any] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 2
    # Advisory flags that change source resolution before dispatch.
    if getattr(args, "origin", None) == "config" or getattr(args, "origin", None) == "global_catalog":
        args.offline = True
    ctx = Context(args, api_client_factory=api_client_factory)
    try:
        handler = _HANDLERS[args.command]
        return handler(ctx, args)
    except CliError as exc:
        emit_error(args, exc.message, exc.code)
        return exc.code
    except BrokenPipeError:
        return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
