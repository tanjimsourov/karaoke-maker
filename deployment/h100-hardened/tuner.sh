#!/bin/bash
# Adaptive scheduler: fills the GPU (96-99% target) up to the ~15.3 GB usable
# VRAM ceiling, scaling gpu_slots 1..6 by measured VRAM/util; scales workers
# 10..20 and render threads by CPU and system RAM. Samples every 5 min with
# hysteresis; edits ftp-gpu.h100.json in place (next 30s cycle picks it up).
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
CFG="$DIR/config-h100/ftp-gpu.h100.json"
VRAM_TARGET=15.3

busy_pct() {
  read -r _ u1 n1 s1 i1 w1 q1 sq1 irq1 s1r1 < /proc/stat
  sleep 5
  read -r _ u2 n2 s2 i2 w2 q2 sq2 irq2 s2r2 < /proc/stat
  t1=$((u1+n1+s1+i1+w1+q1+sq1+irq1+s1r1)); t2=$((u2+n2+s2+i2+w2+q2+sq2+irq2+s2r2))
  idle=$(( (i2-i1) + (w2-w1) )); tot=$((t2-t1))
  [ "$tot" -gt 0 ] && echo $(( 100 - idle*100/tot )) || echo 0
}
gpu_pct() { nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits | head -1 | tr -d ' '; }
vram_used_gb() { nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1 | tr -d ' ' | awk '{printf "%.1f", $1/1024}'; }
mem_avail_gb() { free -g | awk '/Mem:/{print $7}'; }
get() { python3 -c "import json;print(json.load(open('$CFG'))['$1'])"; }
adj() { python3 - "$CFG" "$1" "$2" <<'EOF'
import json,sys
p,f,v=sys.argv[1],sys.argv[2],int(sys.argv[3])
c=json.load(open(p)); c[f]=v; json.dump(c,open(p,'w'),indent=2)
EOF
}

cooldown=0
while true; do
  sleep 300
  CPU=$(busy_pct); GPU=$(gpu_pct); VR=$(vram_used_gb); MEM=$(mem_avail_gb)
  W=$(get workers); SLOTS=$(get gpu_slots); RT=$(get render_threads)
  echo "$(date -u +%FT%TZ) cpu=${CPU}% gpu=${GPU}% vram=${VR}GB/${VRAM_TARGET}GB memAvail=${MEM}GB workers=$W gpu_slots=$SLOTS render_threads=$RT"
  [ "$cooldown" -gt 0 ] && { cooldown=$((cooldown-1)); continue; }
  # System RAM safety first (OOM recovery)
  if [ "$MEM" -lt 10 ] && [ "$W" -gt 10 ]; then
    adj workers $((W-4)); echo "[TUNER] RAM pressure: workers -> $((W-4))"; cooldown=2
  elif [ "$MEM" -lt 16 ] && [ "$RT" -gt 2 ]; then
    adj render_threads 2; echo "[TUNER] RAM guard: render_threads -> 2"; cooldown=2
  # VRAM ceiling: back off one slot only at the 15.3 GB edge
  elif [ "$SLOTS" -gt 1 ] && python3 -c "import sys;sys.exit(0 if float('$VR')>=$VRAM_TARGET-0.1 else 1)"; then
    adj gpu_slots $((SLOTS-1)); echo "[TUNER] VRAM edge ${VR}GB: gpu_slots -> $((SLOTS-1))"; cooldown=1
  # Fill the GPU: more slots while VRAM has headroom or util is below target
  elif [ "$SLOTS" -lt 6 ] && python3 -c "import sys;sys.exit(0 if float('$VR')<${VRAM_TARGET}-1.8 else 1)" && [ "$GPU" -lt 96 ]; then
    adj gpu_slots $((SLOTS+1)); echo "[TUNER] GPU fill ${VR}GB ${GPU}%: gpu_slots -> $((SLOTS+1))"; cooldown=1
  # CPU growth
  elif [ "$CPU" -lt 75 ] && [ "$RT" -lt 6 ]; then
    adj render_threads $((RT+2)); echo "[TUNER] cpu idle: render_threads -> $((RT+2))"; cooldown=2
  elif [ "$CPU" -lt 70 ] && [ "$MEM" -gt 25 ] && [ "$W" -lt 20 ]; then
    adj workers $((W+4)); echo "[TUNER] headroom: workers -> $((W+4))"; cooldown=2
  fi
done
