#!/usr/bin/env bash
# One-command Colab L4 run for Overlook.
#
#   ./tools/colab_l4.sh <account>
#
# Creates an L4 session, uploads a slim tarball (code + verified sample frames), runs the
# GPU pipeline, downloads the processed tracks/search index/benchmark, then stops the
# session and verifies twice that Active assignments is 0.
set -euo pipefail

ACCT="${1:?Usage: $0 <account>}"
SESSION="${OVERLOOK_COLAB_SESSION:-overlook-l4}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARBALL="/tmp/overlook_l4.tgz"
COLAB="${COLAB_ACCT_BIN:-colab-acct}"

usage() { "$COLAB" "$ACCT" usage 2>&1 | grep -E "Current balance|Active assignments" || true; }

echo "== Overlook Colab L4 =="
echo "account: $ACCT   session: $SESSION"
usage

echo "-- packaging repo"
tar czf "$TARBALL" -C "$ROOT" \
  --exclude='.venv' --exclude='__pycache__' --exclude='*.pyc' \
  --exclude='data/live' --exclude='data/crops' --exclude='data/cache' \
  --exclude='*.ts' --exclude='*.mp4' --exclude='*.mkv' --exclude='.pytest_cache' \
  .
echo "   $(du -h "$TARBALL" | cut -f1) $TARBALL"

echo "-- starting clean L4 session"
"$COLAB" "$ACCT" stop -s "$SESSION" >/dev/null 2>&1 || true
"$COLAB" "$ACCT" new -s "$SESSION" --gpu L4

echo "-- uploading repo"
"$COLAB" "$ACCT" upload -s "$SESSION" "$TARBALL" /content/overlook.tgz

echo "-- running GPU pipeline (models download to /content/cache)"
"$COLAB" "$ACCT" exec -s "$SESSION" -f "$ROOT/tools/colab_job.py" --timeout 0

mkdir -p "$ROOT/data/tracks" "$ROOT/data/colab"
for remote in \
  "data/tracks/replay_colab.json" \
  "data/tracks/search_index_colab.json" \
  "data/tracks/reid_embeddings.json" \
  "data/shibuya_benchmark.json" \
  "colab_result.json"; do
  local_name="$(basename "$remote")"
  remote_path="/content/overlook/$remote"
  if [ "$local_name" = "colab_result.json" ]; then
    remote_path="/content/colab_result.json"
  fi
  echo "-- downloading $remote_path"
  "$COLAB" "$ACCT" download -s "$SESSION" "$remote_path" "$ROOT/data/colab/$local_name" 2>/dev/null \
    || echo "   (download skipped: $remote_path)"
done

echo "-- stopping session"
"$COLAB" "$ACCT" stop -s "$SESSION" >/dev/null 2>&1 || true

echo "-- verifying clean shutdown (twice)"
ok=1
for i in 1 2; do
  line="$("$COLAB" "$ACCT" usage 2>&1 | grep "Active assignments" || true)"
  echo "   check $i: ${line:-no usage line}"
  echo "$line" | grep -q "Active assignments: 0" || ok=0
  sleep 4
done
if [ "$ok" -ne 1 ]; then
  echo "WARNING: a Colab assignment still looks active; run: $COLAB $ACCT stop -s $SESSION" >&2
  exit 1
fi

echo
echo "results:"
ls -lh "$ROOT/data/colab" 2>/dev/null || true
echo "done"
