"""On-demand Colab GPU burst runner for Overlook (explicit trigger only).

Safety contract
---------------
* Importing this module does nothing: no torch import, no subprocess, no
  network, no Colab session. Page loads, camera browsing and status reads in
  the server never call this module's runner, so passive GPU burn is 0 CU.
* ``run_burst`` is the only entry point that talks to ``colab-acct`` and it
  is only invoked from an explicit user action: the
  ``POST /api/gpu/run-batch`` endpoint (``server/gpu_batch.py``) or the CLI
  ``python -m pipeline.gpu_burst`` run by an operator in a terminal.
* The runner always stops the session in a ``finally`` block (success or
  failure) and verifies ``Active assignments: 0`` twice after stopping. If a
  session was already active before the burst, it refuses to start at all.
* L4 is requested first; T4 is the fallback when L4 creation fails. If both
  fail (or the account is congested beyond that), it stops cleanly and
  reports the blocker instead of retrying forever.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Callable

from envutil import env

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ACCOUNT = "default"
DEFAULT_SESSION = "overlook-gpu-burst"
DEFAULT_CAMS = [
    "shinjuku-kabukicho-cross",
    "shinjuku-oguard",
    "shibuya-center-gai-arch",
    "shibuya-abc-mart",
    "ts-dot-053e8995",
]
REMOTE_TARBALL = "/content/overlook.tgz"
REMOTE_EVENTS = "/content/overlook/data/gpu_burst/events.json"
REMOTE_SUMMARY = "/content/overlook/data/gpu_burst/summary.json"

Executor = Callable[[list[str]], tuple[int, str]]


def allowed_account() -> str:
    return (env("GPU_ACCOUNT") or DEFAULT_ACCOUNT).strip() or DEFAULT_ACCOUNT


def parse_active_assignments(text: str) -> int | None:
    match = re.search(r"Active assignments:\s*(\d+)", text or "")
    return int(match.group(1)) if match else None


def _default_executor(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


_EXCLUDED_DIRS = {".venv", "__pycache__", ".git", ".pytest_cache", "launch-video"}
_EXCLUDED_PREFIXES = ("data/live", "data/crops", "data/colab", "data/gpu_burst")


def build_tarball(out_path: Path, cams: list[str]) -> Path:
    """Pack the repo (code + chosen sample frames) for upload to Colab."""
    cam_set = set(cams)

    def _filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        if parts and parts[0] in _EXCLUDED_DIRS:
            return None
        if info.name.endswith((".pyc", ".pt")):
            return None
        if info.name.startswith(_EXCLUDED_PREFIXES):
            return None
        if len(parts) >= 3 and parts[0] == "data" and parts[1] == "samples":
            if parts[2] not in cam_set and info.name != "data/samples/index.json":
                return None
        return info

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_path, "w:gz") as tar:
        tar.add(ROOT, arcname=".", filter=_filter)
    return out_path


class BurstRunner:
    """Drives one colab-acct session end to end, with a guaranteed stop."""

    def __init__(
        self,
        *,
        account: str = DEFAULT_ACCOUNT,
        session: str = DEFAULT_SESSION,
        executor: Executor | None = None,
        colab_bin: str | None = None,
        verify_delay_s: float = 4.0,
        log: Callable[[str], None] | None = None,
    ):
        self.account = account
        self.session = session
        self.executor = executor or _default_executor
        self.colab = colab_bin or env("COLAB_ACCT_BIN") or "colab-acct"
        self.verify_delay_s = verify_delay_s
        self.log = log or (lambda msg: print(msg, flush=True))
        self._created = False

    def _cmd(self, *args: str) -> list[str]:
        return [self.colab, self.account, *args]

    def _usage(self) -> tuple[int, str]:
        return self.executor(self._cmd("usage"))

    def _active_now(self) -> int | None:
        _rc, out = self._usage()
        return parse_active_assignments(out)

    def verify_zero_twice(self) -> list[int | None]:
        checks: list[int | None] = []
        for i in range(2):
            checks.append(self._active_now())
            if i == 0:
                time.sleep(self.verify_delay_s)
        return checks

    def stop_and_verify(self) -> list[int | None]:
        self.log(f"-- stopping session {self.session}")
        try:
            self.executor(self._cmd("stop", "-s", self.session))
        except Exception as exc:  # noqa: BLE001 - stop must be best-effort, verify decides
            self.log(f"stop failed (will verify anyway): {exc}")
        checks = self.verify_zero_twice()
        if any(c != 0 for c in checks):
            self.log("WARNING: active assignment still non-zero; retrying stop once")
            try:
                self.executor(self._cmd("stop", "-s", self.session))
            except Exception:  # noqa: BLE001
                pass
            checks = checks + self.verify_zero_twice()
        self._created = False
        return checks

    def run_burst(
        self,
        *,
        gpu: str = "L4",
        cams: list[str] | None = None,
        max_frames: int = 3,
        skip_qwen: bool = False,
        local_dir: Path | None = None,
        tarball: Path | None = None,
        build: bool = True,
    ) -> dict:
        cams = list(cams or DEFAULT_CAMS)
        local_dir = Path(local_dir or ROOT / "data" / "gpu_burst")
        local_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()
        summary: dict = {
            "started_at": started,
            "account": self.account,
            "session": self.session,
            "requested_gpu": gpu,
            "cams": cams,
            "max_frames": max_frames,
            "skip_qwen": skip_qwen,
            "steps": [],
            "error": None,
        }
        steps = summary["steps"]

        _rc, usage_out = self._usage()
        active = parse_active_assignments(usage_out)
        balance = re.search(r"Current balance:\s*([0-9.]+)", usage_out or "")
        summary["balance_before"] = balance.group(1) if balance else None
        steps.append(f"usage before: Active assignments={active}")
        self.log(f"== GPU burst == account={self.account} session={self.session} gpu={gpu}")
        self.log(f"usage before: {usage_out.strip().splitlines()[-3:] if usage_out else 'no output'}")
        if active != 0:
            summary["error"] = (
                f"refusing to start: Active assignments={active} before burst; "
                "another session may be running (left untouched)"
            )
            summary["verify_checks"] = self.verify_zero_twice()
            summary["finished_at"] = time.time()
            return summary

        chosen_gpu = None
        try:
            preferences = [gpu] if gpu == "T4" else ["L4", "T4"]
            for candidate in preferences:
                steps.append(f"creating {candidate} session")
                self.log(f"-- creating {candidate} session {self.session}")
                rc, out = self.executor(self._cmd("new", "-s", self.session, "--gpu", candidate))
                if rc == 0:
                    chosen_gpu = candidate
                    self._created = True
                    break
                steps.append(f"{candidate} creation failed rc={rc}: {out.strip()[-300:]}")
                self.log(f"{candidate} unavailable (rc={rc}); trying next preference")
            if chosen_gpu is None:
                raise RuntimeError(
                    "could not create a Colab session (L4 congested/unavailable and T4 fallback failed)"
                )
            summary["gpu"] = chosen_gpu

            if build:
                tarball = tarball or (local_dir / "overlook-burst.tgz")
                steps.append("packaging repo tarball")
                self.log("-- packaging repo tarball")
                build_tarball(Path(tarball), cams)
            steps.append("uploading tarball")
            self.log("-- uploading repo tarball")
            rc, out = self.executor(
                self._cmd("upload", "-s", self.session, str(tarball), REMOTE_TARBALL)
            )
            if rc != 0:
                raise RuntimeError(f"upload failed rc={rc}: {out.strip()[-300:]}")

            script = ROOT / "scripts" / "colab_gpu_burst.py"
            exec_cmd = self._cmd(
                "exec",
                "-s",
                self.session,
                "-f",
                str(script),
                "--timeout",
                "0",
                "--env",
                f"OVERLOOK_BURST_CAMS={','.join(cams)}",
                "--env",
                f"OVERLOOK_BURST_MAX_FRAMES={int(max_frames)}",
                "--env",
                f"OVERLOOK_BURST_SKIP_QWEN={'1' if skip_qwen else '0'}",
            )
            steps.append("running four-model pipeline on Colab GPU")
            self.log("-- running four-model pipeline on Colab GPU (exec --timeout 0)")
            rc, out = self.executor(exec_cmd)
            if out:
                self.log(out[-4000:])
            if rc != 0:
                raise RuntimeError(f"remote burst exec failed rc={rc}")

            for remote, local_name in (
                (REMOTE_EVENTS, "events.json"),
                (REMOTE_SUMMARY, "summary.json"),
            ):
                steps.append(f"downloading {local_name}")
                self.log(f"-- downloading {remote}")
                rc, out = self.executor(
                    self._cmd("download", "-s", self.session, remote, str(local_dir / local_name))
                )
                if rc != 0:
                    steps.append(f"download skipped for {local_name}: {out.strip()[-200:]}")
                    summary.setdefault("warnings", []).append(f"download failed: {local_name}")
        except Exception as exc:  # noqa: BLE001 - recorded honestly, stop still runs below
            summary["error"] = str(exc)[:500]
            steps.append(f"error: {summary['error']}")
            self.log(f"ERROR: {summary['error']}")
        finally:
            if self._created or chosen_gpu is not None:
                summary["verify_checks"] = self.stop_and_verify()
            else:
                summary["verify_checks"] = self.verify_zero_twice()

        summary["finished_at"] = time.time()
        summary["elapsed_s"] = round(summary["finished_at"] - started, 1)
        summary["active_zero_verified"] = all(c == 0 for c in summary["verify_checks"])
        (local_dir / "burst-runner-summary.json").write_text(
            json.dumps(summary, indent=2) + "\n"
        )
        self.log(
            f"done in {summary['elapsed_s']}s error={summary['error']} "
            f"active_zero_verified={summary['active_zero_verified']}"
        )
        return summary


def run_burst(**kwargs) -> dict:
    return BurstRunner().run_burst(**kwargs)


def main() -> int:
    ap = argparse.ArgumentParser(description="Explicit on-demand Colab GPU burst (never passive).")
    ap.add_argument("--account", default=None, help="colab-acct account (default from env/fixed)")
    ap.add_argument("--gpu", default="L4", choices=["L4", "T4"])
    ap.add_argument("--session", default=DEFAULT_SESSION)
    ap.add_argument("--cams", default=None, help="comma-separated camera ids")
    ap.add_argument("--max-frames", type=int, default=3)
    ap.add_argument("--skip-qwen", action="store_true")
    args = ap.parse_args()
    account = args.account or allowed_account()
    if account != allowed_account():
        print(f"refusing account {account!r}; only {allowed_account()!r} is allowed")
        return 2
    summary = BurstRunner(account=account, session=args.session).run_burst(
        gpu=args.gpu,
        cams=args.cams.split(",") if args.cams else None,
        max_frames=args.max_frames,
        skip_qwen=args.skip_qwen,
    )
    print(json.dumps(summary, indent=2))
    return 0 if summary.get("error") is None and summary.get("active_zero_verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
