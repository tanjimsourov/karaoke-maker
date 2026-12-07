#!/bin/bash
# Auto-recovery entrypoint (Vast onstart / manual): brings the batch back up
# after any reboot, exit or OOM. Idempotent; safe to run repeatedly.
set -uo pipefail
DEPLOY=/workspace/deploy
PRO=/workspace/pro
LOG=$DEPLOY/logs
mkdir -p "$LOG" "$DEPLOY/work" "$DEPLOY/out" "$DEPLOY/logs"

# System deps (no-op if present)
if ! command -v ffmpeg >/dev/null 2>&1; then
  (apt-get update -qq && apt-get install -y -qq ffmpeg fonts-dejavu-core fonts-liberation) >> "$LOG/start_all.log" 2>&1 || true
fi

# Native hardened loop: only one instance at a time
if pgrep -f 'ftp_cloud_batch.py' >/dev/null 2>&1; then
  echo "$(date -u +%FT%TZ) batch already running" >> "$LOG/start_all.log"
  exit 0
fi
cd "$DEPLOY"
set -a; . ./secrets.env; set +a
export KARAOKE_CLOUD_HOST=1 CONTENT_FLAG_ACTION=blur KARAOKE_ALLOW_MODEL_DOWNLOAD=1 \
       OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2
if [ ! -d "$PRO/.venv-zoom" ]; then
  echo "$(date -u +%FT%TZ) venv missing; running setup" >> "$LOG/start_all.log"
  (cd "$PRO" && KARAOKE_CLOUD_HOST=1 python3 tools/cloud_ftp_workspace.py setup --compute cuda) >> "$LOG/setup.log" 2>&1
fi
nohup bash "$DEPLOY/batch_loop.sh" >> "$LOG/loop-supervisor.log" 2>&1 &
echo "$(date -u +%FT%TZ) batch loop relaunched (pid $!)" >> "$LOG/start_all.log"

# Adaptive tuner
if ! pgrep -f 'tuner.sh' >/dev/null 2>&1; then
  nohup bash "$DEPLOY/tuner.sh" >> "$LOG/tuner.log" 2>&1 &
  echo "$(date -u +%FT%TZ) tuner relaunched" >> "$LOG/start_all.log"
fi
