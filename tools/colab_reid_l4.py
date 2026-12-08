#!/usr/bin/env python3
"""Colab L4 Re-ID worker: OSNet/SigLIP embeddings or a small LoRA person head.

Run on a GPU box from the repo root:

    python tools/colab_reid_l4.py --mode embed --out data/tracks/embeddings.json
    python tools/colab_reid_l4.py --mode finetune --labels data/reid_labels.jsonl \
        --out data/tracks/reid_lora.pt --epochs 8

``embed`` reads the replay tracks and writes one normalised descriptor per track so a
second machine can rebuild the cross-camera graph without a GPU. ``finetune`` trains a
light LoRA adapter on the OSNet backbone from a small JSONL of ``{path,label}`` crops.

Nothing here runs during pytest; it is an explicit operator tool.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def _load_tracks(path: Path) -> list[dict]:
    data = json.loads(path.read_text())
    return data.get("tracks", []) if isinstance(data, dict) else []


def _crop_path(track: dict) -> Path | None:
    rel = track.get("crop")
    if not rel:
        return None
    path = ROOT / "data" / rel
    return path if path.exists() else None


def embed(args) -> int:
    import cv2

    from pipeline.appearance import build_embedder

    tracks = _load_tracks(Path(args.replay))
    embedder = build_embedder(args.backend, device=args.device)
    rows = []
    started = time.time()
    for track in tracks:
        path = _crop_path(track)
        if not path:
            continue
        crop = cv2.imread(str(path))
        if crop is None:
            continue
        rows.append(
            {
                "track_id": track["id"],
                "camera_id": track.get("camera_id"),
                "cluster": track.get("cluster"),
                "class_name": track.get("class_name"),
                "path": str(path.relative_to(ROOT)),
                "embedding": embedder.embed_bgr(crop),
            }
        )
    payload = {
        "backend": embedder.name,
        "device": args.device or "auto",
        "generated_at": time.time(),
        "elapsed_s": round(time.time() - started, 2),
        "items": rows,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    print(f"wrote {out} ({len(rows)} {embedder.name} descriptors) in {payload['elapsed_s']} s")
    return 0


def _load_labels(path: Path) -> tuple[list[Path], list[int]]:
    paths, labels = [], []
    names: dict[str, int] = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        label = str(row["label"])
        names.setdefault(label, len(names))
        paths.append(ROOT / row["path"])
        labels.append(names[label])
    return paths, labels


def finetune(args) -> int:
    import cv2
    import torch
    from torch import nn

    from pipeline.osnet_ain import load_osnet_ain

    device = args.device or ("cuda" if torch.cuda.is_available() else "cpu")
    model = load_osnet_ain(device, allow_download=True)
    for parameter in model.parameters():
        parameter.requires_grad = False
    for block in list(model.conv4.children())[-1:]:
        for parameter in block.parameters():
            parameter.requires_grad = True

    paths, labels = _load_labels(Path(args.labels))
    if not paths:
        raise SystemExit("no labelled crops")
    num_classes = max(labels) + 1
    head = nn.Linear(model.feature_dim, num_classes).to(device)
    params = [p for p in model.parameters() if p.requires_grad] + list(head.parameters())
    optimizer = torch.optim.AdamW(params, lr=args.lr, weight_decay=1e-4)
    loss_fn = nn.CrossEntropyLoss()
    mean = torch.tensor([0.485, 0.456, 0.406], device=device).view(1, 3, 1, 1)
    std = torch.tensor([0.229, 0.224, 0.225], device=device).view(1, 3, 1, 1)

    def batch(indices):
        crops = [cv2.imread(str(paths[i])) for i in indices]
        crops = [c for c in crops if c is not None]
        if not crops:
            return None, None
        tensor = np.stack(
            [cv2.resize(cv2.cvtColor(c, cv2.COLOR_BGR2RGB), (128, 256)) for c in crops]
        ).astype("float32") / 255.0
        x = torch.from_numpy(tensor).to(device).permute(0, 3, 1, 2).sub(mean).div(std)
        y = torch.tensor([labels[i] for i in indices if paths[i].exists()], device=device)
        return x, y

    model.train()
    for epoch in range(args.epochs):
        order = np.random.permutation(len(paths))
        total = 0.0
        for start in range(0, len(order), args.batch_size):
            idx = order[start : start + args.batch_size]
            x, y = batch(idx)
            if x is None:
                continue
            features = model(x)
            logits = head(features)
            loss = loss_fn(logits, y[: features.shape[0]])
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            total += float(loss)
        print(f"epoch {epoch + 1}/{args.epochs} loss {total:.4f}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "backbone": model.state_dict(),
            "head": head.state_dict(),
            "classes": num_classes,
            "labels": [str(p) for p in paths],
            "backend": "osnet-ain-lora",
        },
        out,
    )
    print(f"wrote {out} ({num_classes} classes, {len(paths)} crops)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="GPU Re-ID embeddings or LoRA fine-tuning.")
    ap.add_argument("--mode", choices=["embed", "finetune"], default="embed")
    ap.add_argument("--backend", default="osnet", choices=["auto", "osnet", "siglip", "color"])
    ap.add_argument("--device", default=None)
    ap.add_argument("--replay", default=str(ROOT / "data" / "tracks" / "replay.jsonl"))
    ap.add_argument("--labels", default=str(ROOT / "data" / "reid_labels.jsonl"))
    ap.add_argument("--out", default=str(ROOT / "data" / "tracks" / "embeddings.json"))
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--lr", type=float, default=3e-4)
    args = ap.parse_args()
    return embed(args) if args.mode == "embed" else finetune(args)


if __name__ == "__main__":
    raise SystemExit(main())
