#!/usr/bin/env bash
# Colab L4 indoor benchmark launcher: 30-stream decode + calibrated Re-ID.
#
#   ./tools/colab_indoor_run.sh [account]
#
# HARD RULES (GPU anti-leak law):
#   * Both Colab accounts are checked for a free assignment first; only one
#     is ever charged. Accounts present on this host are checked locally;
#     the MacBook account (default) is checked read-only over ssh when
#     reachable. This launcher never starts a session on the remote side.
#   * Teardown is guaranteed: a trap on EXIT/INT/TERM stops the session on
#     every path, the exec runs under a hard `timeout`, and a heartbeat
#     prints while the job runs.
#   * Budget: if the measured CU spend after teardown exceeds 6, this
#     script fails loudly.
#   * After teardown, "Active assignments: 0" must be observed TWICE.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SESSION="${OVERLOOK_INDOOR_SESSION:-overlook-indoor-bench}"
COLAB="${COLAB_ACCT_BIN:-colab-acct}"
TARBALL="/tmp/overlook_indoor_bench.tgz"
JOB_TIMEOUT_S="${OVERLOOK_INDOOR_JOB_TIMEOUT_S:-1500}"
CU_CAP="6"
STARTED="$(date +%s)"

usage_line() { "$COLAB" "$1" usage 2>&1 | grep -E "Current balance|Active assignments" || true; }
balance_of() { "$COLAB" "$1" usage 2>&1 | sed -n 's/.*Current balance: \([0-9.]*\).*/\1/p' | head -1; }
active_of() { "$COLAB" "$1" usage 2>&1 | sed -n 's/.*Active assignments: \([0-9]*\).*/\1/p' | head -1; }

echo "== Overlook indoor Colab bench =="
echo "session: $SESSION  job timeout: ${JOB_TIMEOUT_S}s  CU cap: $CU_CAP"

# --- check both accounts, pick a free local one ---------------------------
echo "-- checking Colab accounts (free assignment required)"
pick=""
for acct in default default; do
  if [ -f "/home/dev/secure/colab-accounts/${acct}.json" ]; then
    echo "account $acct (this host):"
    usage_line "$acct"
    if [ -z "$pick" ] && [ "$(active_of "$acct")" = "0" ]; then pick="$acct"; fi
  else
    echo "account $acct: no credential on this host (1-account-per-device rule)"
  fi
done
if ssh -o ConnectTimeout=5 -o BatchMode=yes macbook 'bash -lc "export PATH=\$HOME/.local/bin:\$PATH; colab-acct default usage" 2>/dev/null | grep -E "Current balance|Active assignments"'; then
  echo "account default checked read-only on MacBook above (never charged from here if local pick exists)"
else
  echo "account default: MacBook not reachable for the read-only check (noted, continuing with local accounts only)"
fi
ACCT="${1:-$pick}"
if [ -z "$ACCT" ]; then
  echo "ERROR: no free Colab account found; refusing to launch" >&2
  exit 1
fi
if [ "$(active_of "$ACCT")" != "0" ]; then
  echo "ERROR: account $ACCT already has an active assignment; refusing to launch" >&2
  exit 1
fi
BAL_BEFORE="$(balance_of "$ACCT")"
echo "charging account: $ACCT  balance before: $BAL_BEFORE CU"

teardown_done=0
teardown() {
  if [ "$teardown_done" = "1" ]; then return 0; fi
  teardown_done=1
  echo "-- teardown: stopping session $SESSION on $ACCT"
  "$COLAB" "$ACCT" stop -s "$SESSION" >/dev/null 2>&1 || true
}
trap teardown EXIT INT TERM

heartbeat() {
  while true; do
    sleep 30
    echo "heartbeat $(date +%H:%M:%S) elapsed=$(( $(date +%s) - STARTED ))s (session $SESSION on $ACCT)"
  done
}
heartbeat &
HEARTBEAT_PID=$!

echo "-- packaging repo"
tar czf "$TARBALL" -C "$ROOT" \
  --exclude='.venv' --exclude='.git' --exclude='launch-video' --exclude='__pycache__' --exclude='*.pyc' \
  --exclude='data/live' --exclude='data/crops' --exclude='data/cache' \
  --exclude='data/indoor_demo/raw' --exclude='data/indoor_demo/thumbnails' --exclude='data/colab' \
  --exclude='data/camera_catalog.jsonl' --exclude='data/global_catalog.json' --exclude='data/samples' \
  --exclude='docs/radar.jpg' \
  --exclude='*.ts' --exclude='*.mp4' --exclude='*.mkv' --exclude='.pytest_cache' \
  .
echo "   $(du -h "$TARBALL" | cut -f1) $TARBALL"

echo "-- starting clean L4 session"
"$COLAB" "$ACCT" stop -s "$SESSION" >/dev/null 2>&1 || true
"$COLAB" "$ACCT" new -s "$SESSION" --gpu L4 || { echo "ERROR: could not start L4 session; teardown via trap" >&2; exit 1; }

echo "-- uploading repo"
"$COLAB" "$ACCT" upload -s "$SESSION" "$TARBALL" /content/overlook.tgz || { echo "ERROR: upload failed" >&2; exit 1; }

echo "-- running indoor bench job (hard timeout ${JOB_TIMEOUT_S}s, up to 2 attempts)"
JOB_RC=1
for attempt in 1 2; do
  remaining=$(( JOB_TIMEOUT_S - ( $(date +%s) - STARTED ) ))
  if [ "$remaining" -le 60 ]; then
    echo "job budget exhausted before attempt $attempt"
    break
  fi
  echo "exec attempt $attempt (timeout ${remaining}s)"
  timeout "$remaining" "$COLAB" "$ACCT" exec -s "$SESSION" -f "$ROOT/tools/colab_indoor_bench.py" --timeout 0
  JOB_RC=$?
  echo "attempt $attempt exit code: $JOB_RC"
  if [ "$JOB_RC" = "0" ]; then break; fi
  echo "attempt $attempt failed; session state:"
  usage_line "$ACCT"
  sleep 5
done

mkdir -p "$ROOT/data/indoor_demo"
"$COLAB" "$ACCT" download -s "$SESSION" /content/indoor_bench/indoor_bench_metrics.json "$ROOT/data/indoor_demo/benchmark_metrics.json" 2>/dev/null \
  || echo "(metrics download skipped — job may have timed out before writing)"

kill "$HEARTBEAT_PID" 2>/dev/null || true
teardown
trap - EXIT INT TERM

echo "-- verifying clean shutdown (twice)"
ok=1
for i in 1 2; do
  line="$("$COLAB" "$ACCT" usage 2>&1 | grep "Active assignments" || true)"
  echo "   check $i: ${line:-no usage line}"
  echo "$line" | grep -q "Active assignments: 0" || ok=0
  sleep 4
done

BAL_AFTER="$(balance_of "$ACCT")"
SPENT="$(python3 -c "print(round(float('${BAL_BEFORE:-0}') - float('${BAL_AFTER:-0}'), 4))" 2>/dev/null || echo "?")"
echo "balance before: $BAL_BEFORE CU  after: $BAL_AFTER CU  spent: $SPENT CU (cap $CU_CAP)"
python3 - "$SPENT" "$CU_CAP" <<'PY' || ok=0
import sys
try:
    spent, cap = float(sys.argv[1]), float(sys.argv[2])
except Exception:
    sys.exit(1)
sys.exit(0 if spent <= cap or spent < 0 else 1)
PY

if [ "$ok" -ne 1 ]; then
  echo "ERROR: teardown verification failed or CU cap exceeded; run: $COLAB $ACCT stop -s $SESSION" >&2
  exit 1
fi
echo "done: metrics at $ROOT/data/indoor_demo/benchmark_metrics.json"
