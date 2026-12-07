"""OSNet-AIN x1.0 (Omni-Scale Network with attribute-aware instance norm).

Architecture follows the public Omni-Scale Re-ID design (Zhou et al., ICCV 2019 /
TPAMI 2021). It is vendored here so the pipeline has no dependency on the archived
``torchreid`` package. We load a 512-D person embedding checkpoint trained on
sports + GSR-style crops (HF: ``Ynniss/osnet_ain``), and fall back to an ImageNet OSNet
only if the checkpoint cannot be fetched.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import torch
from torch import nn
from torch.nn import functional as F

from envutil import env

_DEFAULT_CACHE = Path.home() / ".cache" / "overlook"
CACHE_DIR = Path(env("CACHE", str(_DEFAULT_CACHE)) or _DEFAULT_CACHE)
CKPT_URL = "https://huggingface.co/Ynniss/osnet_ain/resolve/main/best_ain_full.zip"
CKPT_NAME = "osnet_ain_x1_0.zip"


class ConvLayer(nn.Module):
    def __init__(self, in_ch, out_ch, kernel, stride=1, padding=0, groups=1, IN=False):
        super().__init__()
        self.conv = nn.Conv2d(
            in_ch, out_ch, kernel, stride=stride, padding=padding, bias=False, groups=groups
        )
        self.bn = nn.InstanceNorm2d(out_ch, affine=True) if IN else nn.BatchNorm2d(out_ch)
        self.relu = nn.ReLU()

    def forward(self, x):
        return self.relu(self.bn(self.conv(x)))


class Conv1x1(nn.Module):
    def __init__(self, in_ch, out_ch, stride=1, groups=1):
        super().__init__()
        self.conv = nn.Conv2d(
            in_ch, out_ch, 1, stride=stride, padding=0, bias=False, groups=groups
        )
        self.bn = nn.BatchNorm2d(out_ch)
        self.relu = nn.ReLU()

    def forward(self, x):
        return self.relu(self.bn(self.conv(x)))


class Conv1x1Linear(nn.Module):
    def __init__(self, in_ch, out_ch, stride=1, bn=True):
        super().__init__()
        self.conv = nn.Conv2d(in_ch, out_ch, 1, stride=stride, padding=0, bias=False)
        self.bn = nn.BatchNorm2d(out_ch) if bn else None

    def forward(self, x):
        x = self.conv(x)
        return self.bn(x) if self.bn is not None else x


class LightConv3x3(nn.Module):
    def __init__(self, in_ch, out_ch):
        super().__init__()
        self.conv1 = nn.Conv2d(in_ch, out_ch, 1, stride=1, padding=0, bias=False)
        self.conv2 = nn.Conv2d(
            out_ch, out_ch, 3, stride=1, padding=1, bias=False, groups=out_ch
        )
        self.bn = nn.BatchNorm2d(out_ch)
        self.relu = nn.ReLU()

    def forward(self, x):
        return self.relu(self.bn(self.conv2(self.conv1(x))))


class LightConvStream(nn.Module):
    def __init__(self, in_ch, out_ch, depth):
        super().__init__()
        assert depth >= 1
        layers = [LightConv3x3(in_ch, out_ch)]
        layers += [LightConv3x3(out_ch, out_ch) for _ in range(depth - 1)]
        self.layers = nn.Sequential(*layers)

    def forward(self, x):
        return self.layers(x)


class ChannelGate(nn.Module):
    def __init__(self, in_ch, num_gates=None, reduction=16):
        super().__init__()
        num_gates = num_gates or in_ch
        self.global_avgpool = nn.AdaptiveAvgPool2d(1)
        self.fc1 = nn.Conv2d(in_ch, in_ch // reduction, 1, bias=True)
        self.relu = nn.ReLU()
        self.fc2 = nn.Conv2d(in_ch // reduction, num_gates, 1, bias=True)
        self.gate_activation = nn.Sigmoid()

    def forward(self, x):
        g = self.global_avgpool(x)
        g = self.fc2(self.relu(self.fc1(g)))
        return x * self.gate_activation(g)


class OSBlock(nn.Module):
    def __init__(self, in_ch, out_ch, reduction=4, T=4, **kwargs):
        super().__init__()
        mid = out_ch // reduction
        self.conv1 = Conv1x1(in_ch, mid)
        self.conv2 = nn.ModuleList([LightConvStream(mid, mid, t) for t in range(1, T + 1)])
        self.gate = ChannelGate(mid)
        self.conv3 = Conv1x1Linear(mid, out_ch)
        self.downsample = Conv1x1Linear(in_ch, out_ch) if in_ch != out_ch else None

    def forward(self, x):
        identity = x
        x1 = self.conv1(x)
        x2 = 0
        for stream in self.conv2:
            x2 = x2 + self.gate(stream(x1))
        x3 = self.conv3(x2)
        if self.downsample is not None:
            identity = self.downsample(identity)
        return F.relu(x3 + identity)


class OSBlockINin(nn.Module):
    def __init__(self, in_ch, out_ch, reduction=4, T=4, **kwargs):
        super().__init__()
        mid = out_ch // reduction
        self.conv1 = Conv1x1(in_ch, mid)
        self.conv2 = nn.ModuleList([LightConvStream(mid, mid, t) for t in range(1, T + 1)])
        self.gate = ChannelGate(mid)
        self.conv3 = Conv1x1Linear(mid, out_ch, bn=False)
        self.downsample = Conv1x1Linear(in_ch, out_ch) if in_ch != out_ch else None
        self.IN = nn.InstanceNorm2d(out_ch, affine=True)

    def forward(self, x):
        identity = x
        x1 = self.conv1(x)
        x2 = 0
        for stream in self.conv2:
            x2 = x2 + self.gate(stream(x1))
        x3 = self.IN(self.conv3(x2))
        if self.downsample is not None:
            identity = self.downsample(identity)
        return F.relu(x3 + identity)


class OSNetAIN(nn.Module):
    def __init__(self, num_classes=1, feature_dim=512):
        super().__init__()
        blocks = [
            [OSBlockINin, OSBlockINin],
            [OSBlock, OSBlockINin],
            [OSBlockINin, OSBlock],
        ]
        layers = [2, 2, 2]
        channels = [64, 256, 384, 512]
        self.feature_dim = feature_dim
        self.conv1 = ConvLayer(3, channels[0], 7, stride=2, padding=3, IN=True)
        self.maxpool = nn.MaxPool2d(3, stride=2, padding=1)
        self.conv2 = self._make_layer(blocks[0], layers[0], channels[0], channels[1])
        self.pool2 = nn.Sequential(Conv1x1(channels[1], channels[1]), nn.AvgPool2d(2, stride=2))
        self.conv3 = self._make_layer(blocks[1], layers[1], channels[1], channels[2])
        self.pool3 = nn.Sequential(Conv1x1(channels[2], channels[2]), nn.AvgPool2d(2, stride=2))
        self.conv4 = self._make_layer(blocks[2], layers[2], channels[2], channels[3])
        self.conv5 = Conv1x1(channels[3], channels[3])
        self.global_avgpool = nn.AdaptiveAvgPool2d(1)
        self.fc = nn.Sequential(
            nn.Linear(feature_dim, feature_dim),
            nn.BatchNorm1d(feature_dim),
            nn.ReLU(),
        )
        self.classifier = nn.Linear(feature_dim, num_classes)

    @staticmethod
    def _make_layer(block_types, count, in_ch, out_ch):
        layers = [block_types[0](in_ch, out_ch)]
        layers += [block_types[1](out_ch, out_ch) for _ in range(count - 1)]
        return nn.Sequential(*layers)

    def featuremaps(self, x):
        x = self.conv1(x)
        x = self.maxpool(x)
        x = self.conv2(x)
        x = self.pool2(x)
        x = self.conv3(x)
        x = self.pool3(x)
        x = self.conv4(x)
        x = self.conv5(x)
        return x

    def forward(self, x):
        x = self.featuremaps(x)
        v = self.global_avgpool(x).flatten(1)
        return self.fc(v)


def _download_checkpoint(timeout: int = 300) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    dest = CACHE_DIR / CKPT_NAME
    if dest.exists() and dest.stat().st_size > 20_000_000:
        return dest
    partial = dest.with_suffix(".part")
    curl = shutil.which("curl")
    if curl:
        subprocess.run(
            [curl, "-L", "--fail", "--max-time", str(timeout), "-o", str(partial), CKPT_URL],
            check=True,
        )
    else:
        import urllib.request

        urllib.request.urlretrieve(CKPT_URL, partial)
    partial.replace(dest)
    return dest


def load_osnet_ain(device: str = "cpu", allow_download: bool = True) -> OSNetAIN:
    model = OSNetAIN(num_classes=1)
    path = CACHE_DIR / CKPT_NAME
    if not path.exists() and allow_download:
        try:
            path = _download_checkpoint()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "OSNet-AIN checkpoint unavailable; set OVERLOOK_OSNET_CKPT or place "
                f"{path} ({exc})"
            ) from exc
    if not path.exists():
        raise FileNotFoundError(f"missing OSNet-AIN checkpoint at {path}")

    ckpt = torch.load(path, map_location="cpu", weights_only=False)
    state = ckpt.get("ema") or ckpt.get("model") or ckpt
    clean = {}
    for k, v in state.items():
        if k.startswith("backbone."):
            k = k[len("backbone.") :]
        if k.startswith("classifier."):
            continue
        clean[k] = v
    missing, unexpected = model.load_state_dict(clean, strict=False)
    if len(missing) > 4:
        raise RuntimeError(f"OSNet-AIN checkpoint mismatch, missing={missing[:6]}")
    model.to(device).eval()
    return model


class OSNetEmbedder:
    """L2-normalised 512-D appearance embeddings for person crops."""

    def __init__(self, device: str | None = None, allow_download: bool = True):
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model = load_osnet_ain(self.device, allow_download=allow_download)
        self.mean = torch.tensor([0.485, 0.456, 0.406], device=self.device).view(1, 3, 1, 1)
        self.std = torch.tensor([0.229, 0.224, 0.225], device=self.device).view(1, 3, 1, 1)

    @torch.no_grad()
    def embed_bgr(self, crop_bgr) -> list[float]:
        import cv2

        img = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
        img = cv2.resize(img, (128, 256), interpolation=cv2.INTER_LINEAR)
        x = torch.from_numpy(img).to(self.device).float().permute(2, 0, 1).unsqueeze(0) / 255.0
        x = (x - self.mean) / self.std
        feat = self.model(x)
        feat = F.normalize(feat, p=2, dim=1)
        return feat[0].cpu().numpy().astype("float32").tolist()
