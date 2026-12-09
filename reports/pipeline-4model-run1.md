# Overlook 4-Model Pipeline — Live GPU Benchmark (Run 1)

**Date:** 2026-12-09 · **Host:** Oracle Mumbai (`default` Colab account) · **GPU:** Tesla T4 (L4 congested; T4 fallback per plan) · **CU spent:** 0.28 (190.57 → 190.29, `Active assignments: 0` verified twice after `stop --all`)

## Resolved checkpoints (exact HF / Ultralytics ids that ran)

| Stage | Requested | Resolved (ran) | Fallback behaviour |
|---|---|---|---|
| 1. Pose+Track | `yolo26*-pose.pt` | `yolo26s-pose.pt` (forced for the benchmark; `yolo26n-pose.pt` auto-resolved in the first probe run) | Chain: yolo26n → yolo26s → yolo11n/s/m-pose → yolo11n; winner logged |
| 2a. Visual search | SigLIP 2 NaFlex | `google/siglip2-base-patch16-naflex` | 224 variant, then SigLIP-1, on load failure |
| 2b. ReID | `facebook/dinov3-vits16-pretrain-lvd1689m` | `facebook/dinov2-small` (384-dim) | DINOv3 repo exists but is **gated (`manual`)** — HF probe reported it cleanly and the loader fell back to DINOv2-Small without failing |
| 3. VLM (event-gated) | `Qwen/Qwen3-VL-4B-Instruct` | `Qwen/Qwen3-VL-4B-Instruct` (4-bit NF4 via bitsandbytes) | Qwen3-VL-2B, then Qwen2.5-VL-3B; per-candidate bf16 retries |

## Per-stage latency (mean, Tesla T4, imgsz 1920, conf 0.2)

| Stage | Mean | Notes |
|---|---|---|
| 1. YOLO26-Pose + ByteTrack | 461.8 ms/frame (~2.2 fps-like) | 6 frames; first-frame CUDA warmup included in the mean |
| 2a. SigLIP 2 NaFlex embed | 2881.8 ms/call | Once per new track (2 crops, one batch); includes first-call warmup |
| 2b. DINO embed | 32.2 ms/call (~31/s) | Once per new track |
| 3. Qwen3-VL-4B generate | 10452.4 ms/fire | Event-gated (2 fires, one per track); checkpoint load excluded from timing |

Recon runs on the same T4 with CPU-offloaded bf16 measured ~106–122 s/fire for Stage 3; the final numbers above are the clean full-GPU 4-bit path.

## Functional verification

- **Frames:** 6 real cached frames, `shibuya-center-gai-arch` (rainy night; 2 foreground pedestrians, track ids 1 and 2 — matches the operator banner count region).
- **Events emitted:** 7 TrackEvents, schema `track-event-v1`, each with bbox, 17-point pose, 768-dim `siglip_vec`, 384-dim `dino_vec`, confidence, frame size.
- **Plain-English search (SigLIP 2):** `"person in street"` → track 1 (0.123), track 2 (0.106); `"walking pedestrian"` similar; `"vehicle on road"` scores lowest (0.026/0.024) — correct ranking on a person-only scene.
- **Cross-camera ReID (DINO):** cosine(track1, track2) = **0.4638** (SigLIP cosine 0.8846) — distinct people scored as distinct by DINO.
- **Qwen3-VL JSON (real output):**
  - Track 1: `"A person in a dark hooded outfit and boots stands in a dimly lit area."` attributes `[dark hooded outfit, boots, white face mask, low light]`, confidence 0.8.
  - Track 2: `"A person in a hooded jacket and dark pants is walking away from the camera in a dimly lit outdoor setting."`, confidence 0.7.

## Pipeline wiring

- `pipeline/track_events.py` — Unified Typed Track-Event Stream (`TrackEvent`, `TrackEventStream`, `VlmTrigger` gate).
- `pipeline/four_model.py` — Stage 1–3 implementations with logged fallback chains + `FourModelPipeline` orchestrator.
- `scripts/colab_overlook_l4.py` — live benchmark driver (also runnable with `--allow-cpu` for smoke checks).
- Tests: `tests/test_four_model.py` (9 tests, offline/stubbed backends).

## Caveats

- L4 was congested (two creation attempts produced no session); numbers are T4, expect Stage 1/3 to improve materially on L4.
- Stage 2a mean is warmup-dominated (single batch); steady-state per-crop cost is far lower.
- DINOv3 weights are gated-manual on HF; production should either accept the DINOv2-Small fallback or complete the Meta license request.
