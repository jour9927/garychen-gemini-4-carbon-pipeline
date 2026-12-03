#!/usr/bin/env bash
# Sync tracked code, configs (non-secret), and assets from alan-hub -> B850M master repo.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSH_CFG="$ROOT/configs/ssh_b850_config"
REMOTE_HOST="b850"
REMOTE_DIR="/home/alan-eagle/garychen-gemini4-carbon/repo"
QUIET=0
FORCE_OVERWRITE=0

for arg in "$@"; do
  case "$arg" in
    --quiet) QUIET=1 ;;
    --force) FORCE_OVERWRITE=1 ;;
  esac
done

RSYNC_SSH="ssh -F $SSH_CFG"
RSYNC_FLAGS=(-az)
[[ "$FORCE_OVERWRITE" == "0" ]] && RSYNC_FLAGS+=(--update)
[[ "$QUIET" == "0" ]] && RSYNC_FLAGS+=(--itemize-changes)

ssh -F "$SSH_CFG" -o BatchMode=yes -o ConnectTimeout=6 "$REMOTE_HOST" "mkdir -p '$REMOTE_DIR'"

rsync "${RSYNC_FLAGS[@]}" -e "$RSYNC_SSH" \
  --exclude='.git/' \
  --exclude='.venv/' \
  --exclude='.worker_mps/' \
  --exclude='.runtime/' \
  --exclude='__pycache__/' \
  --exclude='*.pyc' \
  --exclude='.DS_Store' \
  --exclude='outputs/' \
  --exclude='reference_channel/videos/' \
  --exclude='reference_channel/frames_*/' \
  --exclude='configs/youtube_token*.json' \
  --exclude='configs/*client_secret*.json' \
  --exclude='configs/*secret*' \
  --exclude='configs/telegram.json' \
  --exclude='configs/gemini.json' \
  --exclude='configs/colab_token.txt' \
  --exclude='configs/colab_endpoint.json' \
  --exclude='configs/b850_endpoint.json' \
  --exclude='.env' \
  --exclude='*.log' \
  "$ROOT/" "${REMOTE_HOST}:${REMOTE_DIR}/"

if [[ "$QUIET" == "0" ]]; then
  echo "[sync_hub_to_b850] OK -> ${REMOTE_HOST}:${REMOTE_DIR}"
fi
