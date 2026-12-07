"""Environment helpers shared by ingestion, pipeline and server.

New deployments use the ``OVERLOOK_`` prefix. Legacy ``SAMARITAN_`` names stay as a
silent fallback so existing shells and services keep working after the rename.
"""

from __future__ import annotations

import os

PREFIX = "OVERLOOK"
LEGACY_PREFIX = "SAMARITAN"


def env(name: str, default: str | None = None) -> str | None:
    """Read ``OVERLOOK_<name>``, then legacy ``SAMARITAN_<name>``, then ``default``."""
    modern = os.environ.get(f"{PREFIX}_{name}")
    if modern is not None:
        return modern
    legacy = os.environ.get(f"{LEGACY_PREFIX}_{name}")
    if legacy is not None:
        return legacy
    return default


def env_flag(name: str, default: bool = True) -> bool:
    raw = env(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "off", "no", "")


def env_path(name: str, default):
    raw = env(name)
    return default if raw in (None, "") else raw
