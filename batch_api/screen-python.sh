#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
for path in "$ROOT"/.venv-screen/lib/python3.11/site-packages/nvidia/*/lib; do
  if [[ -d "$path" ]]; then LD_LIBRARY_PATH="$path:${LD_LIBRARY_PATH:-}"; fi
done
export LD_LIBRARY_PATH
exec "$ROOT/.venv-screen/bin/python" "$@"
