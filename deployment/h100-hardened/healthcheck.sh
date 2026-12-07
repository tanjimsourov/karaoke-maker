#!/bin/bash
# Container healthcheck: heartbeat freshness + GPU visibility + disk headroom.
HB=/app/work/heartbeat
[ -f "$HB" ] || exit 1
AGE=$(( $(date +%s) - $(cat "$HB") ))
[ "$AGE" -lt 900 ] || exit 1
nvidia-smi --query-gpu=name --format=csv,noheader >/dev/null 2>&1 || exit 1
FREE_KB=$(df -k /app/work | awk 'NR==2 {print $4}')
[ "$FREE_KB" -gt 5242880 ] || exit 1
exit 0
