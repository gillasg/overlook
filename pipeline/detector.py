"""YOLOv11 detection + ByteTrack tracking wrapper."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from envutil import env

_DEFAULT_CACHE = Path.home() / ".cache" / "overlook"
CACHE_DIR = Path(env("CACHE", str(_DEFAULT_CACHE)) or _DEFAULT_CACHE)
CACHE_DIR.mkdir(parents=True, exist_ok=True)
DEFAULT_WEIGHTS = str(CACHE_DIR / "yolo11n.pt")

PERSON = 0
VEHICLE_CLASSES = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}
KEEP_CLASSES = [PERSON, *VEHICLE_CLASSES]
COCO_NAMES = {0: "person", 2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}


@dataclass
class Detection:
    track_id: int
    cls_id: int
    cls_name: str
    conf: float
    xyxy: tuple[float, float, float, float]

    @property
    def foot(self) -> tuple[float, float]:
        x1, y1, x2, y2 = self.xyxy
        return ((x1 + x2) / 2.0, y2 - max(1.0, (y2 - y1) * 0.02))

    @property
    def area(self) -> float:
        x1, y1, x2, y2 = self.xyxy
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)


class YoloByteTracker:
    """One tracker per camera so ByteTrack state never leaks across feeds."""

    def __init__(
        self,
        weights: str | None = None,
        device: str | None = None,
        imgsz: int = 960,
        conf: float = 0.25,
        iou: float = 0.5,
        tracker: str = "bytetrack.yaml",
    ):
        from ultralytics import YOLO

        self.weights = weights or env("YOLO_WEIGHTS", DEFAULT_WEIGHTS) or DEFAULT_WEIGHTS
        self.device = device or _preferred_device()
        self.imgsz = imgsz
        self.conf = conf
        self.iou = iou
        self.tracker = tracker
        self.model = YOLO(self.weights)

    def update(self, frame_bgr: np.ndarray) -> list[Detection]:
        result = self.model.track(
            frame_bgr,
            persist=True,
            tracker=self.tracker,
            classes=KEEP_CLASSES,
            conf=self.conf,
            iou=self.iou,
            imgsz=self.imgsz,
            device=self.device,
            verbose=False,
        )[0]
        boxes = result.boxes
        if boxes is None or len(boxes) == 0:
            return []
        ids = boxes.id
        dets: list[Detection] = []
        for i in range(len(boxes)):
            cls_id = int(boxes.cls[i].item())
            tid = int(ids[i].item()) if ids is not None else -1
            dets.append(
                Detection(
                    track_id=tid,
                    cls_id=cls_id,
                    cls_name=COCO_NAMES.get(cls_id, str(cls_id)),
                    conf=float(boxes.conf[i].item()),
                    xyxy=tuple(float(v) for v in boxes.xyxy[i].tolist()),
                )
            )
        return dets


def _cuda_available() -> bool:
    try:
        import torch

        return torch.cuda.is_available()
    except Exception:  # noqa: BLE001
        return False


def _preferred_device() -> str:
    """Best available accelerator: CUDA, then Apple Silicon MPS, then CPU.

    Verified on the MacBook (torch 2.15.0 / ultralytics 8.4.234): the
    yolo26n-pose predict/track path runs entirely on MPS with no CPU
    fallback ops (it also completes with PYTORCH_ENABLE_MPS_FALLBACK=0).
    """
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
        if torch.backends.mps.is_available():
            return "mps"
    except Exception:  # noqa: BLE001
        pass
    return "cpu"
