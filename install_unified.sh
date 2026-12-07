#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ -f .env.unified.secret ]] || { echo 'Copy your private secret file to .env.unified.secret first; never commit it.' >&2; exit 1; }
chmod 600 .env.unified.secret
if grep -qxF 'UNIFIED_API_KEY=replace-with-a-long-private-token' .env.unified.secret; then echo 'Replace the example key first.' >&2; exit 1; fi
# The two Docker commands are git pull and this compose build+launch wrapper.
if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  docker compose --env-file .env.unified -f compose.unified.yml up -d --build --wait --wait-timeout 3600
  docker compose --env-file .env.unified -f compose.unified.yml ps
  exit
fi
# Existing Vast Docker rental: install into the allocated container, not Docker-in-Docker.
command -v nvidia-smi >/dev/null
nvidia-smi --query-gpu=index,name,memory.total --format=csv
expected=$(sed -n 's/^BATCH_GPU_DEVICES=//p' .env.unified)
IFS=, read -ra configured_gpus <<< "$expected"
[[ $(nvidia-smi --query-gpu=index --format=csv,noheader | wc -l) -eq ${#configured_gpus[@]} ]] || { echo 'Visible GPUs do not match BATCH_GPU_DEVICES' >&2; exit 1; }
if [[ $(id -u) == 0 ]]; then SUDO=(); else SUDO=(sudo); fi
mkdir -p unified-runtime
if [[ -f unified-runtime/supervisor.pid ]] && kill -0 "$(cat unified-runtime/supervisor.pid)" 2>/dev/null; then
  echo 'A supervisor is running; stop it gracefully before upgrading.' >&2; exit 1
fi
if [[ -f batch-data/api.pid ]] && kill -0 "$(cat batch-data/api.pid)" 2>/dev/null; then
  echo 'The old batch API is running; stop it gracefully before upgrading.' >&2; exit 1
fi
"${SUDO[@]}" apt-get update
"${SUDO[@]}" apt-get install -y --no-install-recommends ffmpeg libsndfile1 libgomp1 libgl1 fonts-dejavu-core fonts-liberation ca-certificates git build-essential cmake curl openssl nginx python3-venv
# apt may start distro nginx on port 80, but our gateway has its own config/port.
command -v nvcc >/dev/null || { echo 'CUDA compiler nvcc missing; use a Vast PyTorch CUDA devel template' >&2; exit 1; }
bash batch_api/install_dependencies.sh
K2_CUDA_ARCH="${K2_CUDA_ARCH:-$(sed -n 's/^K2_CUDA_ARCH=//p' .env.unified)}" \
K2_BUILD_JOBS="${K2_BUILD_JOBS:-$(sed -n 's/^K2_BUILD_JOBS=//p' .env.unified)}" \
bash unified/build_k2.sh
# Use the preferred port when mapped; otherwise choose an unused assigned port.
# Keep the selected port out of the Git-tracked configuration.
preferred=${UNIFIED_HTTPS_PORT:-$(sed -n 's/^UNIFIED_HTTPS_PORT=//p' .env.unified)}
internal=$(python3 -m unified.ports "$preferred")
export UNIFIED_HTTPS_PORT="$internal"
printf '%s\n' "$internal" > unified-runtime/https-port
var=VAST_TCP_PORT_$internal
if [[ -z ${!var:-} ]]; then
  echo "No external port mapping found; use an SSH tunnel or check Vast IP Port Info. Internal HTTPS port: $internal"
else
  echo "External HTTPS port: ${!var} (443 required for a portless URL)."
fi
bash unified/launch_native.sh
python3 -m unified.wait_ready --timeout "${UNIFIED_STARTUP_TIMEOUT:-3600}"
echo 'For HTTPS clients, securely copy unified-runtime/tls/ca.pem (public CA only).'
