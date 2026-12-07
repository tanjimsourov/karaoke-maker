#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
exec .venv/bin/python gpu_dispatch.py --gpus "${1:-0}"
