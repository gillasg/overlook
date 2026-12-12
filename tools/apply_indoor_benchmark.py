#!/usr/bin/env python3
"""Fold Colab benchmark metrics into the indoor replay payload.

Author: Angad Gill

Reads ``data/indoor_demo/benchmark_metrics.json`` (downloaded by
``tools/colab_indoor_run.sh``) and writes the measured Re-ID candidates +
threshold into ``data/indoor_demo/indoor.json`` under ``reid`` and a
summary under ``benchmark``. Refuses to run without a metrics file that
contains a Re-ID result, so placeholder numbers can never ship.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "data" / "indoor_demo" / "benchmark_metrics.json"
PAYLOAD = ROOT / "data" / "indoor_demo" / "indoor.json"


def main() -> int:
    metrics = json.loads(METRICS.read_text())
    reid = metrics.get("reid") or {}
    if not reid.get("available"):
        raise SystemExit("benchmark_metrics.json has no available Re-ID result; not updating payload")
    payload = json.loads(PAYLOAD.read_text())
    result = reid["result"]
    payload["reid"] = {
        "threshold": reid["thresholds"]["tau_match"],
        "tau_reject": reid["thresholds"]["tau_reject"],
        "embedder": reid["embedder"],
        "candidates": reid["sample_candidates"],
        "precision": result["precision"],
        "recall": result["recall"],
        "abstained_pct": result["abstained_pct"],
        "note": "Measured on Colab L4 (OSNet-AIN, WILDTRACK ground-truth crops, head band blurred). Below tau_match => abstained in the console.",
    }
    payload["benchmark"] = {
        "source_file": "data/indoor_demo/benchmark_metrics.json",
        "decode": metrics.get("decode_benchmark"),
        "nvdec": metrics.get("nvdec"),
        "reid_result": result,
    }
    PAYLOAD.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    print(
        f"updated {PAYLOAD}: reid threshold={payload['reid']['threshold']} "
        f"precision={result['precision']} recall={result['recall']} abstained_pct={result['abstained_pct']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
