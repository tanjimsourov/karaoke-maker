#!/bin/sh
set -eu
# CTranslate2 and PyTorch use the same CUDA/cuDNN libraries in the isolated env.
project_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
for path in "$project_root"/.venv-zoom/lib/python3.11/site-packages/nvidia/*/lib; do
    if [ -d "$path" ]; then LD_LIBRARY_PATH="$path:${LD_LIBRARY_PATH:-}"; fi
done
export LD_LIBRARY_PATH
exec "$@"
