#!/usr/bin/env python3
"""Colab L4 job: extract the uploaded repo, install extras, run the GPU pipeline.

Executed remotely by ``tools/colab_l4.sh`` through ``colab-acct <account> exec``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/content/overlook")
TARBALL = Path("/content/overlook.tgz")


def run(cmd, **kwargs):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kwargs)


def main() -> int:
    started = time.time()
    if TARBALL.exists():
        ROOT.mkdir(parents=True, exist_ok=True)
        run(["tar", "xzf", str(TARBALL), "-C", str(ROOT)])
    if not (ROOT / "config" / "clusters.json").exists():
        raise SystemExit(f"repo not found at {ROOT}")

    run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-q",
            "--no-input",
            "ultralytics",
            "transformers",
            "sentencepiece",
            "lapx",
            "opencv-python-headless<5",
            "httpx[socks]",
        ]
    )

    import torch

    print("torch", torch.__version__, "cuda", torch.cuda.is_available())
    if torch.cuda.is_available():
        print("gpu", torch.cuda.get_device_name(0))

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["OVERLOOK_CACHE"] = "/content/cache"
    # A larger YOLO variant is affordable on L4 and helps with 20-40 px pedestrians.
    env.setdefault("OVERLOOK_YOLO_WEIGHTS", "/content/cache/yolo11m.pt")
    env["OVERLOOK_REID_EMBEDDER"] = "osnet"

    # Pull the OSNet-AIN person/vehicle checkpoint once, then embed every crop with it.
    run(
        [
            sys.executable,
            "-c",
            "from pipeline.osnet_ain import _download_checkpoint; print(_download_checkpoint())",
        ],
        cwd=str(ROOT),
        env=env,
    )
    out = ROOT / "data" / "tracks" / "replay_colab.json"
    idx = ROOT / "data" / "tracks" / "search_index_colab.json"
    run(
        [
            sys.executable,
            "-m",
            "pipeline.run_local",
            "--cluster",
            "all",
            "--device",
            "cuda",
            "--output",
            str(out),
            "--search-index",
            str(idx),
            "--max-tracks",
            "80",
        ],
        cwd=str(ROOT),
        env=env,
    )
    run(
        [
            sys.executable,
            "tools/colab_reid_l4.py",
            "--mode",
            "embed",
            "--backend",
            "osnet",
            "--device",
            "cuda",
            "--replay",
            str(out),
            "--out",
            str(ROOT / "data" / "tracks" / "reid_embeddings.json"),
        ],
        cwd=str(ROOT),
        env=env,
    )
    run([sys.executable, "tools/shibuya_benchmark.py", "--all-frames", "--device", "cuda"], cwd=str(ROOT), env=env)

    result = {
        "ok": True,
        "elapsed_s": round(time.time() - started, 1),
        "cuda": torch.cuda.is_available(),
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "replay": str(out),
        "search_index": str(idx),
        "replay_bytes": out.stat().st_size if out.exists() else 0,
        "search_index_bytes": idx.stat().st_size if idx.exists() else 0,
    }
    Path("/content/colab_result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    print(f"COLAB_JOB_DONE in {time.time() - started:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
