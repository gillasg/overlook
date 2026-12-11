"""Run the full pipeline locally on captured frames (CPU or GPU).

    .venv/bin/python -m pipeline.run_local --cluster all

This is the same code path used on Colab L4; only ``--device cuda`` changes.
"""

from __future__ import annotations

import argparse
import time

from .engine import SEARCH_INDEX_PATH, run
from .siglip_search import SearchIndex
from ingest.sources import load_config


def main(argv: list[str] | None = None) -> int:
    clusters = ["all", *load_config()["clusters"].keys()]
    ap = argparse.ArgumentParser(description="Detect, track, project and index real frames.")
    ap.add_argument("--cluster", default="all", choices=clusters)
    ap.add_argument("--device", default=None, help="cpu, cuda or mps (default: auto)")
    ap.add_argument("--max-tracks", type=int, default=60, help="max tracks kept per camera")
    ap.add_argument("--samples", default=None, help="sample directory (default data/samples)")
    ap.add_argument("--output", default=None, help="replay JSON path")
    ap.add_argument("--search-index", default=None, help="SigLIP search index path")
    ap.add_argument("--skip-search", action="store_true", help="skip SigLIP indexing")
    ap.add_argument("--query", action="append", default=None, help="extra plain-English query to demo")
    args = ap.parse_args(argv)

    started = time.time()
    payload = run(
        args.cluster,
        device=args.device,
        max_tracks=args.max_tracks,
        samples_dir=args.samples,
        output=args.output,
        search_index_path=args.search_index,
        build_search=not args.skip_search,
    )
    print("\nsummary")
    for name, c in payload["clusters"].items():
        print(
            f"  {name:12s} {c['track_count']:3d} tracks  "
            f"{c['entity_count']:3d} entities  {c['duration']:.1f}s replay"
        )
    print(f"  {payload['stats']}")

    if not args.skip_search:
        idx = SearchIndex.load(args.search_index or SEARCH_INDEX_PATH)
        queries = args.query or [
            "red jacket with backpack",
            "yellow cab",
            "white delivery truck",
            "person in a black coat",
        ]
        print("\nplain-English search")
        for q in queries:
            hits = idx.search(q, k=3)
            print(f"  {q!r}")
            if not hits:
                print("    (no crops indexed)")
                continue
            for h in hits:
                print(
                    f"    {h['score']:.3f}  {h['class_name']:10s} {h['camera_id']:26s} "
                    f"({h['lat']:.5f}, {h['lon']:.5f})"
                )
    print(f"\ndone in {time.time() - started:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
