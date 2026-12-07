#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
# Prerequisites installed by your server administrator: NVIDIA driver, Python
# 3.11 or 3.12 with venv, FFmpeg, ffprobe and libsndfile.
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
# Published matched reference builds, including Blackwell CUDA support.
.venv/bin/python -m pip install torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cu128
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install --no-deps nudenet==3.4.2
.venv/bin/python -m pip freeze > deployment-resolved.txt
printf '%s\n' 'Environment installed. Run prepare_models.py, then the GPU preflight and pilot.'
