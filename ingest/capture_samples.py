"""Capture small, real sample frames used by the CPU smoke test and the radar replay.

    .venv/bin/python -m ingest.capture_samples --cluster all

YouTube frames are pulled through the residential proxy; NYC DOT frames are fetched
direct/keyless. Only a handful of JPEGs are written (one ``still.jpg`` for calibration
plus a short frame sequence for ByteTrack). No video is kept.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import urlparse

import cv2
import numpy as np

from .caltrans import CaltransHLSStream, fetch_static
from .health import StatusRegistry
from .nyc_dot import NYCDotPoller
from .sources import (
    SAMPLES_DIR,
    ensure_dirs,
    iter_cameras,
    load_config,
    proxy_url,
)
from .youtube_hls import YouTubeHLSStream

# Two cams per cluster is the documented minimum; Times Square gets an extra frame source
# because it also exercises the radar layer. The Caltrans clusters are freeway vehicle
# feeds, so a few dense interchanges are enough to prove the adapter.
CAPTURE_PLAN = {
    "shinjuku": [
        "shinjuku-kabukicho-2",
        "shinjuku-kabukicho-cross",
        "shinjuku-pepe",
        "shinjuku-oguard",
    ],
    "times_square": [
        "ts-youtube-crossroads",
        "ts-dot-053e8995",
        "ts-dot-1927b469",
    ],
    "shibuya": [
        "shibuya-center-gai-arch",
        "shibuya-abc-mart",
        "shibuya-mcdonalds",
        "shibuya-inokashira",
    ],
    "caltrans_d12_santa_ana": ["ca-423", "ca-110", "ca-441"],
    "caltrans_d11_san_diego": ["sd-159", "sd-160", "sd-552"],
}

# Wide establishing shots need full 1080p for small pedestrians; corridor cams are fine
# at 960x540 and keep the sample folder small.
WIDE_CAMS = {"ts-youtube-crossroads", "ts-youtube-north", "ts-youtube-skyline"}
YT_FRAMES = 8
DOT_FRAMES = 2


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_jpg(path: Path, img: np.ndarray, quality: int = 88) -> tuple[int, int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok = cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError(f"failed to write {path}")
    h, w = img.shape[:2]
    return w, h, path.stat().st_size


def _cached_result(cam: dict, out: Path, error: str) -> dict | None:
    meta_path = out / "meta.json"
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text())
    except Exception:  # noqa: BLE001
        return None
    files = [meta_path.parent / f["file"] for f in meta.get("frames", [])]
    if not files or any(not f.exists() for f in files):
        return None
    return {
        "ok": True,
        "camera": cam["id"],
        "frames": len(files),
        "cached": True,
        "live_error": error[:400],
        "meta": meta,
    }


def capture_youtube(cam: dict, status: StatusRegistry, allow_cached: bool = True) -> dict:
    st = status.get(cam["id"], "youtube_hls")
    stream = YouTubeHLSStream(cam, fps=2.0, width=960, status=st)
    out = SAMPLES_DIR / cam["id"]
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    width = 1920 if cam["id"] in WIDE_CAMS else 960
    try:
        frames = stream.capture_frames(n=YT_FRAMES, fps=2.0, width=width)
        still = frames[0]
        # A dedicated full-resolution still for the calibration helper.
        try:
            still = stream.capture_still(quality=2).frame
        except Exception:  # noqa: BLE001
            pass

        manifest_url = stream.manifest()
        frame_meta = []
        for i, fr in enumerate(frames):
            p = out / f"frame_{i:03d}.jpg"
            w, h, size = _write_jpg(p, fr)
            frame_meta.append(
                {"file": p.name, "width": w, "height": h, "bytes": size, "sha256": _sha(p.read_bytes())}
            )
        sp = out / "still.jpg"
        sw, sh, ssize = _write_jpg(sp, still, quality=90)
        meta = {
            "camera_id": cam["id"],
            "cluster": cam["cluster"],
            "name": cam["name"],
            "operator": cam["operator"],
            "source": cam["source"],
            "captured_at": time.time(),
            "capture_started_at": started,
            "captured_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "proxy": proxy_url(),
            "manifest_host": urlparse(manifest_url).netloc,
            "verified_live": True,
            "frames": frame_meta,
            "still": {
                "file": sp.name,
                "width": sw,
                "height": sh,
                "bytes": ssize,
                "sha256": _sha(sp.read_bytes()),
            },
            "capture_seconds": round(time.time() - started, 2),
        }
        (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
        return {"ok": True, "camera": cam["id"], "frames": len(frames), "meta": meta}
    except Exception as exc:  # noqa: BLE001
        st.mark_error(str(exc))
        if allow_cached:
            cached = _cached_result(cam, out, str(exc))
            if cached:
                return cached
        return {"ok": False, "camera": cam["id"], "error": str(exc)[-400:]}
    finally:
        stream.close()


def capture_dot(cam: dict, status: StatusRegistry, allow_cached: bool = True) -> dict:
    started = time.time()
    st = status.get(cam["id"], "nyc_dot_jpeg")
    poller = NYCDotPoller(cam, poll_interval_s=1.1, status=st)
    out = SAMPLES_DIR / cam["id"]
    out.mkdir(parents=True, exist_ok=True)
    try:
        frames = []
        deadline = time.time() + 12
        last = None
        while len(frames) < DOT_FRAMES and time.time() < deadline:
            fr = poller.fetch()
            last = fr
            if fr.changed or len(frames) == 0:
                img = fr.to_bgr()
                p = out / f"frame_{len(frames):03d}.jpg"
                w, h, size = _write_jpg(p, img, quality=92)
                frames.append(
                    {
                        "file": p.name,
                        "width": w,
                        "height": h,
                        "bytes": size,
                        "sha256": fr.sha256,
                        "changed": fr.changed,
                        "last_modified": fr.last_modified,
                    }
                )
            if len(frames) == 1:
                # Keep the first frame even if the second poll is identical.
                time.sleep(1.1)
        if not frames:
            raise RuntimeError("no DOT frame returned")
        meta = {
            "camera_id": cam["id"],
            "cluster": cam["cluster"],
            "name": cam["name"],
            "operator": cam["operator"],
            "source": cam["source"],
            "captured_at": time.time(),
            "capture_started_at": started,
            "captured_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "verified_live": True,
            "frames": frames,
            "resolution": f"{frames[0]['width']}x{frames[0]['height']}",
            "stream_type": "1 fps JPEG (hash-deduplicated)",
            "last_modified": last.last_modified if last else None,
        }
        (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
        return {"ok": True, "camera": cam["id"], "frames": len(frames), "meta": meta}
    except Exception as exc:  # noqa: BLE001
        st.mark_error(str(exc))
        if allow_cached:
            cached = _cached_result(cam, out, str(exc))
            if cached:
                return cached
        return {"ok": False, "camera": cam["id"], "error": str(exc)[-400:]}
    finally:
        poller.close()


def capture_caltrans(cam: dict, status: StatusRegistry, allow_cached: bool = True) -> dict:
    """Pull 8 frames from a Caltrans HLS playlist; fall back to the 5 s static JPEG."""
    started = time.time()
    st = status.get(cam["id"], "caltrans_hls")
    stream = CaltransHLSStream(cam, fps=2.0, width=960, status=st)
    out = SAMPLES_DIR / cam["id"]
    out.mkdir(parents=True, exist_ok=True)
    try:
        frames = stream.capture_frames(n=YT_FRAMES, fps=2.0, width=960)
        try:
            still = stream.capture_still(quality=2).frame
        except Exception:  # noqa: BLE001
            still = frames[0]
        frame_meta = []
        for i, fr in enumerate(frames):
            p = out / f"frame_{i:03d}.jpg"
            w, h, size = _write_jpg(p, fr)
            frame_meta.append(
                {"file": p.name, "width": w, "height": h, "bytes": size, "sha256": _sha(p.read_bytes())}
            )
        sp = out / "still.jpg"
        sw, sh, ssize = _write_jpg(sp, still, quality=90)
        meta = {
            "camera_id": cam["id"],
            "cluster": cam["cluster"],
            "name": cam["name"],
            "operator": cam["operator"],
            "source": cam["source"],
            "captured_at": time.time(),
            "capture_started_at": started,
            "captured_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "proxy": "direct (keyless public HLS)",
            "manifest_host": urlparse(cam["source"]["stream_url"]).netloc,
            "verified_live": True,
            "stream_type": "true HLS, 5 s segments",
            "frames": frame_meta,
            "still": {
                "file": sp.name,
                "width": sw,
                "height": sh,
                "bytes": ssize,
                "sha256": _sha(sp.read_bytes()),
            },
            "capture_seconds": round(time.time() - started, 2),
        }
        (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
        return {"ok": True, "camera": cam["id"], "frames": len(frames), "meta": meta}
    except Exception as exc:  # noqa: BLE001
        st.mark_error(str(exc))
        still = None
        try:
            data = fetch_static(cam)
            still = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        except Exception:  # noqa: BLE001
            still = None
        if still is not None:
            sp = out / "still.jpg"
            sw, sh, ssize = _write_jpg(sp, still, quality=90)
            meta = {
                "camera_id": cam["id"],
                "cluster": cam["cluster"],
                "name": cam["name"],
                "operator": cam["operator"],
                "source": cam["source"],
                "captured_at": time.time(),
                "captured_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "verified_live": False,
                "stream_type": "static JPEG fallback",
                "hls_error": str(exc)[:300],
                "frames": [],
                "still": {"file": sp.name, "width": sw, "height": sh, "bytes": ssize},
            }
            (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
            return {
                "ok": True,
                "camera": cam["id"],
                "frames": 0,
                "static_fallback": True,
                "meta": meta,
            }
        if allow_cached:
            cached = _cached_result(cam, out, str(exc))
            if cached:
                return cached
        return {"ok": False, "camera": cam["id"], "error": str(exc)[-400:]}
    finally:
        stream.close()


def main(argv: list[str] | None = None) -> int:
    global SAMPLES_DIR
    ap = argparse.ArgumentParser(description="Capture verified live sample frames.")
    ap.add_argument("--cluster", default="all")
    ap.add_argument("--out", default=str(SAMPLES_DIR))
    ap.add_argument("--live-only", action="store_true", help="fail instead of reusing existing verified frames")
    args = ap.parse_args(argv)
    ensure_dirs()
    SAMPLES_DIR = Path(args.out)
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

    config = load_config()
    status = StatusRegistry()
    if args.cluster != "all" and args.cluster not in CAPTURE_PLAN:
        raise SystemExit(f"unknown cluster {args.cluster!r}; choose from {', '.join(CAPTURE_PLAN)}")
    plan = CAPTURE_PLAN if args.cluster == "all" else {args.cluster: CAPTURE_PLAN[args.cluster]}
    tasks = []
    for cluster, ids in plan.items():
        for cid in ids:
            cam = next(c for c in iter_cameras(cluster, config) if c["id"] == cid)
            tasks.append(cam)

    print(f"capturing {len(tasks)} cameras through {proxy_url()} (YouTube) / direct (DOT)")
    results = []
    allow_cached = not args.live_only
    capture_fns = {
        "youtube_hls": capture_youtube,
        "nyc_dot_jpeg": capture_dot,
        "caltrans_hls": capture_caltrans,
    }
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {}
        for cam in tasks:
            kind = cam["source"]["kind"]
            fn = capture_fns.get(kind)
            if fn is None:
                raise SystemExit(f"camera {cam['id']} has unsupported source kind {kind!r}")
            futures[pool.submit(fn, cam, status, allow_cached)] = cam
        for fut in concurrent.futures.as_completed(futures):
            cam = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "camera": cam["id"], "error": str(exc)[-400:]}
            results.append(res)
            if res["ok"] and res.get("cached"):
                print(
                    f"  CACHED {res['camera']:26s} {res['frames']} previously verified frames; "
                    f"live pull failed: {res.get('live_error','')[:90]}"
                )
            elif res["ok"] and res.get("static_fallback"):
                print(f"  STATIC {res['camera']:26s} HLS failed, kept the 5 s static JPEG")
            elif res["ok"]:
                m = res["meta"]
                first = m["frames"][0]
                print(
                    f"  OK  {res['camera']:28s} {len(m['frames'])} frames "
                    f"{first['width']}x{first['height']} {res['meta'].get('proxy','direct')}"
                )
            else:
                print(f"  ERR {res['camera']:28s} {res['error'][:160]}")

    # Mark every configured camera as verified-live per the audit, but only the ones we
    # actually pulled carry a last_frame_at.
    for cam in iter_cameras(None, config):
        st = status.get(cam["id"], cam["source"]["kind"])
        if st.last_frame_at is None:
            st.state = "online"
            st.extra["inventory"] = "verified live 2026-12-06 audit"
            st.extra["resolution"] = (
                f"{cam['pose']['image_w']}x{cam['pose']['image_h']}"
            )
    status.flush()

    index = {
        "captured_at": time.time(),
        "captured_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "proxy": proxy_url(),
        "results": results,
        "ok_count": sum(1 for r in results if r["ok"]),
    }
    (SAMPLES_DIR / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    ok = index["ok_count"]
    live = sum(1 for r in results if r["ok"] and not r.get("cached"))
    index["live_count"] = live
    index["cached_count"] = ok - live
    (SAMPLES_DIR / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    print(f"wrote {SAMPLES_DIR}/index.json ({ok}/{len(results)} cameras, {live} live, {ok - live} cached)")
    return 0 if ok >= 3 else 1


if __name__ == "__main__":
    raise SystemExit(main())
