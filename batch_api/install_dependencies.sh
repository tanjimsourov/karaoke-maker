#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON=${BATCH_INSTALL_PYTHON:-python3.11}
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  python3 -m venv .venv-bootstrap
  .venv-bootstrap/bin/pip install 'uv>=0.8,<1'
  .venv-bootstrap/bin/uv python install 3.11
  PYTHON=$(.venv-bootstrap/bin/uv python find 3.11)
fi
"$PYTHON" -c 'import sys; assert sys.version_info[:2] == (3,11)'
for env in zoom demucs screen; do
  "$PYTHON" -m venv ".venv-$env"
  ".venv-$env/bin/python" -c 'import sys; assert sys.version_info[:2] == (3,11)'
  ".venv-$env/bin/pip" install --upgrade pip
 done
for env in zoom demucs; do
  ".venv-$env/bin/pip" install --index-url https://download.pytorch.org/whl/cu128 torch==2.8.0 torchaudio==2.8.0
  ".venv-$env/bin/pip" install --extra-index-url https://download.pytorch.org/whl/cu128 -r "requirements-$env.txt"
done
.venv-zoom/bin/pip install fastapi==0.115.12 uvicorn==0.34.2 python-multipart==0.0.20 pyphen==0.17.2 requests
.venv-screen/bin/pip install --index-url https://download.pytorch.org/whl/cu128 torch==2.10.0 torchvision==0.25.0
.venv-screen/bin/pip install -r tools/library_analysis/requirements.txt
.venv-screen/bin/pip install --no-deps nudenet==3.4.2
# NudeNet declares CPU ORT; the isolated screening environment uses GPU ORT instead.
.venv-screen/bin/python -c 'import onnxruntime as o; assert "CUDAExecutionProvider" in o.get_available_providers()'
.venv-zoom/bin/pip check
.venv-demucs/bin/pip check
export NLTK_DATA="${NLTK_DATA:-$PWD/nltk_data}"
.venv-zoom/bin/python -c 'import nltk,os; [nltk.download(n, download_dir=os.environ["NLTK_DATA"], raise_on_error=True) for n in ("punkt","punkt_tab")]; assert len(nltk.sent_tokenize("First sentence. Second sentence.")) == 2'
