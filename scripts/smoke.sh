#!/usr/bin/env bash
# End-to-end local smoke test: real live frames -> GPU pipeline (CPU here) -> API + UI.
#
#   ./scripts/smoke.sh              # pull fresh frames, then run everything
#   ./scripts/smoke.sh --skip-ingest  # reuse data/samples
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
SKIP_INGEST=0
for arg in "$@"; do
  case "$arg" in
    --skip-ingest) SKIP_INGEST=1 ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

if [ ! -x "$PY" ]; then
  echo "missing $PY" >&2
  echo "setup: uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -r requirements.txt" >&2
  exit 1
fi

cd "$ROOT"
PORT="${OVERLOOK_PORT:-${SAMARITAN_PORT:-8812}}"
LOG="/tmp/overlook/overlook_smoke_server.log"
mkdir -p /tmp/overlook

echo "== 1/5 live frame capture =="
if [ "$SKIP_INGEST" -eq 0 ]; then
  "$PY" -m ingest.capture_samples --cluster all
else
  echo "   skipped (--skip-ingest)"
fi

echo
echo "== 2/5 detection + ByteTrack + homography + OSNet-AIN + SigLIP =="
"$PY" -m pipeline.run_local --cluster all --output data/tracks/replay.jsonl --search-index data/tracks/search_index.json

echo
echo "== 3/5 Shibuya operator-counter benchmark =="
"$PY" tools/shibuya_benchmark.py --all-frames || true

echo
echo "== 4/5 pytest =="
"$PY" -m pytest

echo
echo "== 5/5 API + headless 3D radar =="
"$PY" -m uvicorn server.app:app --host 127.0.0.1 --port "$PORT" > "$LOG" 2>&1 &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT

for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null || {
  echo "server failed to boot; see $LOG" >&2
  tail -30 "$LOG" >&2
  exit 1
}
"$PY" tests/ui_smoke.py --url "http://127.0.0.1:$PORT"
kill "$SERVER_PID" 2>/dev/null || true
wait "$SERVER_PID" 2>/dev/null || true
trap - EXIT

echo
echo "SMOKE PASSED — open the radar with:"
echo "  .venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8811"
