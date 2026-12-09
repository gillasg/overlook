"""Human table rendering and JSON emission for the Overlook CLI (stdlib only)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Iterable


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    text = str(value).replace("\n", " ").replace("\r", " ")
    return text


def table(headers: list[str], rows: Iterable[Iterable[Any]]) -> str:
    """Render an aligned plain-text table with a dashed separator row."""
    body = [[_cell(v) for v in row] for row in rows]
    widths = [len(h) for h in headers]
    for row in body:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(row: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip()

    lines = [fmt(headers), fmt(["-" * w for w in widths])]
    lines.extend(fmt(row) for row in body)
    return "\n".join(lines)


def kv(pairs: Iterable[tuple[str, Any]]) -> str:
    """Render aligned ``key : value`` lines."""
    rows = [(str(k), _cell(v)) for k, v in pairs]
    if not rows:
        return ""
    width = max(len(k) for k, _ in rows)
    return "\n".join(f"{k.ljust(width)} : {v}" for k, v in rows)


def fmt_ts(ts: Any) -> str:
    if ts in (None, ""):
        return "-"
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError, OverflowError):
        return str(ts)


def emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def emit(args: Any, payload: Any, human: str | Callable[[], str]) -> None:
    """Print machine JSON when ``--json`` is set, otherwise the human text."""
    if getattr(args, "json", False):
        emit_json(payload)
    else:
        print(human() if callable(human) else human)


def emit_error(args: Any, message: str, code: int) -> None:
    if args is not None and getattr(args, "json", False):
        emit_json({"error": message, "code": code})
    else:
        print(f"error: {message}", file=sys.stderr)
