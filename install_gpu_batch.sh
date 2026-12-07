#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
# Docker-capable Linux host/VM only, with NVIDIA driver and Container Toolkit.
if ! command -v docker >/dev/null || ! docker info >/dev/null 2>&1; then
  echo 'Docker daemon unavailable. On the existing Vast PyTorch container run bash install_vast_batch.sh instead.' >&2; exit 1
fi
docker compose version
nvidia-smi
bash batch_api/create_env.sh
docker compose --env-file .env.batch-api -f docker-compose.batch-api.yml up -d --build
docker compose -f docker-compose.batch-api.yml ps
echo 'Check health and startup logs; model preparation may still be running. Token: .env.batch-api (private).'
