#!/usr/bin/env bash
# Runs on B850M Master: mirrors code updates & episode outputs back to alan-hub and optionally triggers git push.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HUB_HOST="${GC_ALAN_HUB_SSH:-alan-hub}"
HUB_DIR="/Users/alan_dingchaoliao/Downloads/garychen"
TRIGGER_PUSH=0
SYNC_MP4=0

for arg in "$@"; do
  case "$arg" in
    --trigger-push) TRIGGER_PUSH=1 ;;
    --with-mp4) SYNC_MP4=1 ;;
    --no-mp4) SYNC_MP4=0 ;;
  esac
done

exec 9>/tmp/rickyhuang_sync_hub.lock
if ! flock -n 9; then
  exit 0
fi

# Non-fatal if alan-hub is temporarily offline or asleep
if ! ssh -o BatchMode=yes -o ConnectTimeout=5 "$HUB_HOST" "true" 2>/dev/null; then
  echo "[sync_b850_to_hub] alan-hub unreachable; will retry on next timer tick."
  exit 0
fi

# 1. Mirror newer code/config changes (never secrets/tokens/venvs) B850M -> alan-hub
rsync -az --update \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=6" \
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
  "$ROOT/" "${HUB_HOST}:${HUB_DIR}/"

# 2. Mirror episode artifacts (metadata, VTT, thumbnails, publish packs, upload reports, and optional finished MP4s)
MP4_EXCLUDES=()
if [[ "$SYNC_MP4" == "0" ]]; then
  MP4_EXCLUDES+=(--exclude='*.mp4')
fi

if [[ -d "$ROOT/outputs" ]]; then
  rsync -az --update \
    -e "ssh -o BatchMode=yes -o ConnectTimeout=8" \
    --exclude='frames_tmp/' \
    --exclude='short_frames_tmp/' \
    --exclude='qa_frames/' \
    --exclude='audio_long/' \
    --exclude='audio_short/' \
    --exclude='images/' \
    --exclude='source_screenshots/' \
    --exclude='live_screenshots/' \
    --exclude='_backup_*/' \
    --exclude='*.wav' \
    --exclude='*.ffmpeg.log' \
    --exclude='_tg_stream_tmp.mp4' \
    --exclude='_short_58s_tmp.mp4' \
    --exclude='_render_stage_*.html' \
    --exclude='_thumb_stage.html' \
    --exclude='.DS_Store' \
    "${MP4_EXCLUDES[@]}" \
    "$ROOT/outputs/" "${HUB_HOST}:${HUB_DIR}/outputs/"
fi

if [[ "$TRIGGER_PUSH" == "1" ]]; then
  ssh -o BatchMode=yes -o ConnectTimeout=8 "$HUB_HOST" \
    "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin '$HUB_DIR/bin/hub-sync-push' --auto" || true
fi

echo "[sync_b850_to_hub] OK -> ${HUB_HOST}:${HUB_DIR}"
