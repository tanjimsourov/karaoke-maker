#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
# Run INSIDE the existing Vast PyTorch container; no nested daemon is needed.
nvidia-smi >/dev/null
command -v python3 >/dev/null
command -v ffmpeg >/dev/null || echo 'Installing FFmpeg and runtime dependencies'
if [[ $(id -u) == 0 ]]; then SUDO=(); else SUDO=(sudo); fi
"${SUDO[@]}" apt-get update
"${SUDO[@]}" apt-get install -y --no-install-recommends ffmpeg libsndfile1 libgomp1 libgl1 fonts-dejavu-core fonts-liberation ca-certificates git build-essential python3-venv
bash batch_api/create_env.sh
mkdir -p batch-data
if [[ -f batch-data/api.pid ]] && kill -0 "$(cat batch-data/api.pid)" 2>/dev/null; then
  echo 'Existing service PID is active; stop it explicitly before reinstalling.' >&2; exit 1
fi
bash batch_api/install_dependencies.sh
chmod +x batch_api/screen-python.sh
nohup bash batch_api/start.sh > batch-data/api.log 2>&1 < /dev/null &
printf '%s\n' "$!" > batch-data/api.pid
echo 'Startup launched. Check batch-data/api.log and curl http://127.0.0.1:8081/health (model preparation must finish first).'
echo 'Token is stored in .env.batch-api. Use an SSH tunnel or authenticated HTTPS proxy. Restart via batch_api/start.sh after container restart.'
