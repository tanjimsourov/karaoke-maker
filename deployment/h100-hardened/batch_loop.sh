#!/bin/bash
# Hardened batch loop: heartbeat, exponential backoff, log rotation.
# Zero data loss: receipts on FTP + --keep-work stage resume on restart.
set -uo pipefail
cd /app
mkdir -p /app/logs /app/work
HEARTBEAT=/app/work/heartbeat
BACKOFF=30
MAX_BACKOFF=900
CYCLE=0

while true; do
  date +%s > "$HEARTBEAT"
  CYCLE=$((CYCLE+1))
  echo "[LOOP] cycle=$CYCLE start=$(date -u +%FT%TZ)" >> /app/logs/batch-run.log 2>&1
  .venv-zoom/bin/python -u tools/ftp_cloud_batch.py --config config/ftp-gpu.h100.json >> /app/logs/batch-run.log 2>&1
  RC=$?
  echo "[LOOP] cycle=$CYCLE exit=$RC end=$(date -u +%FT%TZ)" >> /app/logs/batch-run.log 2>&1
  # Log rotation: keep the live log under 40 MB
  if [ -f /app/logs/batch-run.log ] && [ "$(stat -c%s /app/logs/batch-run.log)" -gt 41943040 ]; then
    mv /app/logs/batch-run.log "/app/logs/batch-run.$(date +%s).log"
    gzip -f /app/logs/batch-run.*.log 2>/dev/null || true
    ls -1t /app/logs/batch-run.*.log.gz 2>/dev/null | tail -n +4 | xargs -r rm -f
  fi
  if [ "$RC" -eq 0 ]; then
    BACKOFF=30
  else
    BACKOFF=$(( BACKOFF*2 > MAX_BACKOFF ? MAX_BACKOFF : BACKOFF*2 ))
  fi
  sleep "$BACKOFF"
done
