# Overlook — Project Rules

Overlook is a public CCTV spatial tracking and search engine. Phase 1 built the replay radar;
Phase 2 added the in-app live viewer/wall, explicit LIVE/ARCHIVE provenance, crowd analytics,
cross-camera links and the watchlist alert engine. Phase 3 adds multi-city legal feed
federation (Caltrans D12/D11 plus the existing Tokyo/NYC anchors), a spatio-temporal Re-ID
graph with hand-off timelines, attribute/SigLIP plain-English search, a live-only rolling
baseline anomaly engine and optional isolated `gemini-decision-1` triage.

## Non-negotiables

1. **Only live-verified sources.** Camera IDs, YouTube video IDs, NYC DOT UUIDs, Caltrans
   playlist URLs and cluster coordinates must trace to a verified config entry or a fresh
   live probe stored in `data/samples/*/meta.json`, `source.probe`, or
   `docs/feed-registry.md`. Do not add unverified feeds.
2. **Residential egress for YouTube.** All YouTube traffic goes through
   `OVERLOOK_SOCKS_PROXY` (default `socks5h://127.0.0.1:1081`). Never let a YouTube
   request leave from a datacenter IP. If the proxy is offline, skip YouTube probing and
   report it; do not probe direct.
3. **Read-and-discard.** Pull 5 s HLS segments into memory or `data/live/` (gitignored),
   process them, and delete. Never commit video or large binaries. The frame proxy serves
   one JPEG at a time and never re-broadcasts a stream.
4. **Honest provenance.** A camera, track, link, trajectory or search result is `LIVE`
   only when it comes from the live overlay. Cached captures and replayed tracks stay amber
   `ARCHIVE`. Live proximity links without appearance descriptors must say
   `appearance: unavailable`.
5. **Honest geometry.** Pose-derived homographies are labelled `pose-derived` and
   `verified: false`. Only `tools/calibrate_homography.py` may flip a camera to
   `landmark` / `verified: true`. Caltrans direction is coarse and freeway-only.
6. **Alerts and anomalies evaluate live data only.** A watchlist event or z-score must
   trace to current live detections, never to a fabricated or replayed condition.
7. **Optional AI triage stays optional and isolated.** Gemini triage is disabled unless
   `OVERLOOK_GEMINI_DECISION_ENABLED=1` and `GEMINI_API_KEY`; pytest must never make a
   network call, and the deterministic z-score remains the source of truth.
8. **No AI attribution** in code, docs, commits or UI copy.

## Commands

```bash
.venv/bin/python -m ingest.caltrans --district d12 --lat 33.7909 --lon -117.8904 --radius 1800
.venv/bin/python -m ingest.capture_samples --cluster all
.venv/bin/python -m pipeline.run_local --cluster all
.venv/bin/python -m uvicorn server.app:app --port 8085   # overlook.service runs this on 8085
.venv/bin/pytest
.venv/bin/python tests/ui_minimal_qa.py --url http://127.0.0.1:8085
./scripts/smoke.sh              # ingest + pipeline + pytest + headless UI
./tools/colab_l4.sh <account>   # full L4 run (OSNet + SigLIP + embeddings)
python tools/colab_reid_l4.py --mode embed|finetune
```

## Environment

Use the `OVERLOOK_` prefix. Legacy `SAMARITAN_` variables stay a silent fallback in
`envutil.py`; do not spread the legacy prefix through new code. New Phase 3 variables:
`OVERLOOK_REID_EMBEDDER` (`auto|osnet|siglip|color`),
`OVERLOOK_GEMINI_DECISION_ENABLED`, `OVERLOOK_GEMINI_DECISION_MODEL`, `GEMINI_API_KEY`.

## Layout ownership

- `config/` is the single source of truth for camera geometry. Regenerate with
  `tools/build_cluster_config.py`; do not hand-edit derived FOV polygons. New feeds go in
  the builder's verified registry *and* `docs/feed-registry.md`.
- `ingest/` owns all network access. Pipeline and server must not fetch feeds
  (the one exception is the frame proxy calling `ingest.global_cameras.fetch_snapshot`
  for a single on-demand JPEG when a viewer opens a camera).
  `ingest/hls.py` is the only HLS segment reader; `ingest/caltrans.py` owns DOT probing;
  `ingest/global_cameras.py` owns the keyless Finland/Hong Kong/Sydney snapshot
  catalogue (metadata cached hourly, snapshots fetched on demand).
- `pipeline/` is importable without FastAPI or a browser. `appearance.py` owns embedders,
  `reid_graph.py` owns trajectories, `text_search.py` owns query parsing/ranking,
  `anomaly.py` owns rolling baselines.
- `server/` only reads `data/` and the in-memory `RadarState`; `frames.py` resolves
  cached/live frames, `search.py` owns filtering/ordering, `alerts.py` owns rules,
  `anomaly.py` samples the live overlay every 5 s. `camera_catalog.py` is the single
  runtime loader for `data/camera_catalog.jsonl` (validation, dedupe, cluster meta);
  every catalogue row it admits must be served by `/api/cameras`.
- `web/` is dependency-light vanilla JS + MapLibre from CDN; no build step. Keep panels
  inside `localhost`, keyboard shortcuts documented, and every feed/trajectory badge
  explicit.
