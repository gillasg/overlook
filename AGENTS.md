# Overlook — Project Rules

Overlook is a public CCTV spatial tracking and search engine. Phase 1 built the replay radar; Phase 2 adds the
in-app live viewer/wall, explicit LIVE/ARCHIVE provenance, crowd analytics, cross-camera
links and the watchlist alert engine.

## Non-negotiables

1. **Only live-verified sources.** Camera IDs, YouTube video IDs, NYC DOT UUIDs and
   cluster coordinates must trace to a verified config entry or a fresh live
   probe stored in `data/samples/*/meta.json`. Do not add unverified feeds.
2. **Residential egress for YouTube.** All YouTube traffic goes through
   `OVERLOOK_SOCKS_PROXY` (default `socks5h://127.0.0.1:1081`). Never let a YouTube
   request leave from a datacenter IP.
3. **Read-and-discard.** Pull 5 s HLS segments into memory or `data/live/` (gitignored),
   process them, and delete. Never commit video or large binaries. The frame proxy serves
   one JPEG at a time and never re-broadcasts a stream.
4. **Honest provenance.** A camera, track, link or search result is `LIVE` only when it
   comes from the live overlay. Cached captures and replayed tracks stay amber
   `ARCHIVE`. Never label replay as live to make the demo look busier.
5. **Honest geometry.** Pose-derived homographies are labelled `pose-derived` and
   `verified: false`. Only `tools/calibrate_homography.py` may flip a camera to
   `landmark` / `verified: true`.
6. **Alerts evaluate live data only.** A watchlist event must trace to current live
   detections, never to a fabricated or replayed condition.
7. **No AI attribution** in code, docs, commits or UI copy.

## Commands

```bash
.venv/bin/python -m ingest.capture_samples --cluster all
.venv/bin/python -m pipeline.run_local --cluster all
.venv/bin/python -m uvicorn server.app:app --port 8811
.venv/bin/pytest
.venv/bin/python tests/ui_smoke.py --url http://127.0.0.1:8811
./scripts/smoke.sh              # ingest + pipeline + pytest + headless UI
./tools/colab_l4.sh <account>   # full L4 run
```

## Environment

Use the `OVERLOOK_` prefix. Legacy `SAMARITAN_` variables stay a silent fallback in
`envutil.py`; do not spread the legacy prefix through new code.

## Layout ownership

- `config/` is the single source of truth for camera geometry. Regenerate with
  `tools/build_cluster_config.py`; do not hand-edit derived FOV polygons.
- `ingest/` owns all network access. Pipeline and server must not fetch feeds.
- `pipeline/` is importable without FastAPI or a browser.
- `server/` only reads `data/` and the in-memory `RadarState`; `frames.py` resolves
  cached/live frames, `search.py` owns filtering/ordering, `alerts.py` owns rules.
- `web/` is dependency-light vanilla JS + MapLibre from CDN; no build step. Keep panels
  inside `localhost`, keyboard shortcuts documented, and every feed badge explicit.
