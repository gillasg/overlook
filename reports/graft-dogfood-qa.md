# Overlook Graft Dogfood QA — 2026-12-09

Driven via Graft on MacBook Chrome (new tab 388702980 on
`http://oracle:8085/`; the pre-existing Hugging Face dinov3 tab 388702969
was listed first and left untouched throughout).

## Part A — four-model live wiring (code)

Goal: wire the 4-model Track-Event Stream (YOLO26-Pose + SigLIP 2 NaFlex +
DINOv2/v3-Small + Qwen3-VL-4B) into the live SQLite/API surface so live
cameras serve real detections/embeddings instead of sample tracks only.

### What was already there

- `pipeline/four_model.py` + `pipeline/track_events.py` were complete but
  only exercised by the Colab benchmark script. The live server path
  (`server/live.py`) still used the legacy `YoloByteTracker` (yolo11n,
  non-pose, no embeddings) on the 2 NYC DOT cameras.
- No SQLite store existed; live state was in-memory only.

### Changes (all inside `/home/dev/code/overlook/`)

| File | Change |
|---|---|
| `pipeline/live_store.py` (new) | Thread-safe SQLite `TrackEventStore` (WAL, indexed by cam/track/ts) with `record`, `latest_by_track`, `recent`, `search_text` (cosine over stored SigLIP vectors), `count`/`health`. Every row carries a per-event `provenance`. |
| `pipeline/four_model.py` | `PipelineConfig` gains `enable_siglip/enable_dino/enable_qwen` stage switches (default on, Colab behaviour unchanged). Guards in `process_frame`/`result()` so a disabled/failed stage leaves its field `None` instead of crashing. |
| `server/live.py` | Opt-in live path behind `OVERLOOK_FOUR_MODEL_LIVE=1` (default **off** — production unchanged until enabled). Per-camera `PoseByteTracker`; shared embedders loaded once (`_shared_embedders`); pose detections projected to GPS via the existing homography, embedded once per new track, VLM-gated (Qwen lazy, further gated by `OVERLOOK_FOUR_MODEL_QWEN=1`), persisted to the store. `snapshot()` now surfaces `pose`, `vlm_note`, `model_provenance`, `appearance` (`real embeddings` \| `mock-embeddings` \| `unavailable`), `siglip_available`, `dino_available` per live track. `health()` includes a `four_model` block (mode, resolved checkpoints, blocker, store counts). |
| `server/app.py` | `GET /api/four-model/status` and `GET /api/track-events?camera_id=&limit=` (latest event per track, with provenance). |
| `.gitignore` | Runtime `data/track_events.db*` ignored. |

Fallback ladder (never crashes the overlay): real embedders →
labelled mock embedders with the exact blocker recorded → pose tracker
failure → legacy detector (`detector-only`). Mock vectors are a
deterministic hash of the crop pixels (`MockEmbedder`, 768-d/384-d,
L2-normalised) so the sink/store/API can be exercised end-to-end offline;
they are **never** presented as measurements (`provenance="mock"`,
`appearance="mock-embeddings"`).

### Exact GPU blocker (verified live)

- This host (Oracle): `torch 2.15.0+cu132`, `torch.cuda.is_available() == False`,
  no `nvidia-smi`. HF cache holds only `siglip-base-patch16-224`; the NaFlex
  and DINOv3 checkpoints are not present (DINOv3 is gated).
- Contabo (`ssh vps`, checked first per offload order): 6 vCPUs, no GPU,
  no torch CUDA.
- MacBook (`ssh angad@macbook`, checked second): no torch CUDA available
  to the system python.

So real GPU inference could not run in this batch. The pipeline is wired
end-to-end (pose → embed → VLM gate → SQLite → API → UI fields) and proven
with mock embeddings, clearly labelled. To go live with real weights:
run the server where a GPU exists (or Colab L4 via the existing
`scripts/colab_overlook_l4.py`), set
`OVERLOOK_FOUR_MODEL_LIVE=1 OVERLOOK_FOUR_MODEL_MODE=real`, optionally
`OVERLOOK_FOUR_MODEL_QWEN=1`. Text search additionally needs a real SigLIP
text encoder (mock mode has none, by design).

### Tests

- New `tests/test_four_model_live.py` (4 tests): mock-embedder
  determinism/normalisation, store round-trip + search + provenance,
  live ingest (pose → GPS → store → snapshot fields, `mock` labelled),
  endpoint honest-disabled state.
- Full suite foreground: **148 passed** (incl. the 9 pre-existing
  four-model contract tests). A throwaway server on :8811 with
  `OVERLOOK_FOUR_MODEL_LIVE=1 OVERLOOK_FOUR_MODEL_MODE=mock` served
  `/api/four-model/status`, `/api/track-events` and `/api/health`
  (`four_model` block) correctly; the :8085 production service was not
  restarted in this batch.

## Part B — UX dogfood (MacBook Chrome via Graft)

Method: listed tabs first (HF dinov3 tab present, untouched), opened one
new tab, exercised World → Helsinki → camera → Larger view → NYC →
camera → Hong Kong → Sydney. Screenshots captured per step (Graft screen
files 1796829227432 … 1796829523831).

### What works well

- **World home:** globe + Cities rail (2,091 live · 32 degraded · 0
  archive), World/City/Camera breadcrumb comboboxes, search, Anomaly
  radar / Tripwires / +Camera actions, keyboard hints footer.
- **Breadcrumb dropdowns:** city switch updates rail, filters and counts
  correctly (Helsinki 248, NYC 18 · 14 live, Sydney 253 · 253 live).
- **Theater viewer:** clean right-pane layout — fresh LIVE JPEG with
  detector boxes + confidences (NYC: car 41%, truck 72%/84%), status grid
  (Live now, last-available seconds ago, resolution·fps, live/archive
  counts), LIVE DETECTIONS list, honest empty state ("The feed is live;
  the detector has nothing in frame"). "Larger view" expands to a
  full-bleed live frame (Finland kt45, night IR road, LIVE badge kept).
- **Agency links:** present and correct on every camera checked —
  Fintraffic Finland ↗, NYC DOT ↗, TfNSW Sydney ↗.
- **Fresh JPEGs:** Finland frame 4s ago, NYC 0s ago, Sydney TfNSW night
  frame with on-image timestamp; provenance badges (LIVE vs ARCHIVE) are
  explicit everywhere.
- **3D buildings (NYC):** extruded flat-shaded footprints visible at
  street zoom with labelled streets, FOV cones and live dots tracking
  vehicles. Modest but real.
- **Tripwires:** dwell alert surfaced live ("person … dwelling 346s at
  ts-dot-1927b469").

### Issues found

1. **Map canvas stays dark for several seconds on city switch.**
   Helsinki, Hong Kong and Sydney screenshots at +5s show an empty dark
   map (NYC painted fully once a camera was selected). Feels broken even
   though data is loaded; needs a loading skeleton / tile fade-in.
2. **Hong Kong (1,013 cameras) list still "loading…" at +5s** with no
   progress cue. Largest catalogue needs virtualised/paged rendering or
   at least a determinate spinner.
3. **Map basemap is very dark at city zoom** — streets/buildings barely
   legible until zoomed close (NYC reads well only at street level).
4. **Header chrome collision:** in theater view the filter chips
   (Any/People/Vehicles…) overlap the camera title ("…la Terrisuo",
   "…roadway @ 45 St" truncated behind the chips).
5. **Resolution·fps shows "— · —"** for Finland/Sydney snapshot feeds
   (NYC correctly shows 352×240 · 1). Minor honesty win available:
   show the JPEG's actual dimensions instead of dashes.
6. **"Reading the page" pill** (Graft overlay, not app UI) obscures
   content in screenshots — noted for future QA captures, not an app bug.

### Feature ideas (ranked)

1. **Live embedding badges in theater:** once the four-model path runs
   with real weights, show `pose ✓ · SigLIP ✓ · DINO ✓ · Qwen note`
   chips per detection using the new `appearance`/`model_provenance`
   fields (already in the API) — cheap, high trust signal.
2. **City-switch loading states:** skeleton tiles + camera-count
   progress for big catalogues (HK/Helsinki), and prefetch the selected
   city's tiles on hover of the Cities rail.
3. **Detection timeline scrubber** in theater (last 5m of live
   detections as ticks) — the data model already stores per-event ts.
4. **Cross-camera ReID panel** in theater using stored DINO vectors
   ("same vehicle seen at…") — `TrackEventStore.search_text`/reid
   primitives exist; UI is the missing piece.
5. **"Why this badge?" popover** on LIVE/ARCHIVE (source, age, latency)
   — provenance is already computed server-side; surface it on click.
6. **Keyboard-first camera hopping** ([/] next/prev in city) to match
   the existing 1–9 city shortcuts.

## Verification

- `.venv/bin/pytest -q` → all passing (148 tests).
- Throwaway :8811 server (mock mode) → `/api/four-model/status`,
  `/api/track-events`, `/api/health` verified; production :8085
  untouched and still healthy (86 replay tracks, 2,123 cameras, live
  overlay enabled).
- Graft dogfood screenshots retained in the session screen folder;
  HF dinov3 tab verified still open at the end (388702969).
