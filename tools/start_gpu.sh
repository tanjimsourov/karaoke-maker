#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export CLOUD_ENV_FILE="${CLOUD_ENV_FILE:-.env.gpu}"
if [ ! -f "$CLOUD_ENV_FILE" ]; then
    echo "Configuration missing: $CLOUD_ENV_FILE. Copy .env.gpu.example there and set credentials/storage first." >&2
    exit 1
fi
docker compose version >/dev/null
nvidia-smi >/dev/null
docker compose --env-file "$CLOUD_ENV_FILE" -f compose.gpu.yml config --quiet
docker compose --env-file "$CLOUD_ENV_FILE" -f compose.gpu.yml up --build -d
echo 'Startup requested. Check service health and run preflight before submitting songs:'
printf 'docker compose --env-file "%s" -f compose.gpu.yml exec gpu-worker /app/.venv-zoom/bin/python -m cloud.cli preflight\n' "$CLOUD_ENV_FILE"
