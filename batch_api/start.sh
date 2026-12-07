#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
# Only source the dedicated private runtime file, never the legacy FTP .env.
if [[ -f .env.batch-api && ${BATCH_ENV_INJECTED:-0} != 1 ]]; then
  set -a; source .env.batch-api; set +a
fi
export BATCH_API_TOKEN=${UNIFIED_API_KEY:-${BATCH_API_TOKEN:-}}
: "${BATCH_API_TOKEN:?Set BATCH_API_TOKEN (a long random secret)}"
[[ "$BATCH_API_TOKEN" != replace-with-a-long-random-secret ]] || { echo 'Replace the example token.' >&2; exit 1; }
export BATCH_GPU_DEVICES=${BATCH_GPU_DEVICES:-0,1}
export BATCH_WORKERS_PER_GPU=${BATCH_WORKERS_PER_GPU:-10} KARAOKE_SERVER_THREADS=${KARAOKE_SERVER_THREADS:-1}
export BATCH_MAX_FILES=${BATCH_MAX_FILES:-20}
export CLOUD_ENCODER=${CLOUD_ENCODER:-h264_nvenc}
export KARAOKE_VIDEO_ACCEL=${KARAOKE_VIDEO_ACCEL:-auto}
export CUDA_DEVICE_ORDER=PCI_BUS_ID KARAOKE_SKIP_DOTENV=1 KARAOKE_SERVER_CONTAINER=1 KARAOKE_PROJECT_ROOT="$ROOT"
export KARAOKE_FFMPEG=${KARAOKE_FFMPEG:-$(command -v ffmpeg)}
export KARAOKE_DEMUCS_PYTHON="$ROOT/.venv-demucs/bin/python" BATCH_WORKFLOW_PYTHON="$ROOT/.venv-zoom/bin/python"
export CONTENT_CHECKER_PYTHON="$ROOT/batch_api/screen-python.sh" CONTENT_CHECKER_CONFIG="$ROOT/config/content-checker.json"
export CONTENT_CHECKER_LOCK_DIR="$ROOT/work/content-checker-locks" CONTENT_FLAG_ACTION=${CONTENT_FLAG_ACTION:-blur} CONTENT_BLUR_FALLBACK=${CONTENT_BLUR_FALLBACK:-neutral} KARAOKE_OCR_WORKERS=2
export KARAOKE_MODEL_DIR="$ROOT/models" HF_HOME="$ROOT/models/huggingface" TORCH_HOME="$ROOT/models/torch"
export TMPDIR="$ROOT/tmp" XDG_CACHE_HOME="$ROOT/models/cache" MPLCONFIGDIR="$ROOT/tmp/matplotlib"
export BATCH_API_DATA=${BATCH_API_DATA:-$ROOT/batch-data} NLTK_DATA=${NLTK_DATA:-$ROOT/nltk_data}
export KARAOKE_LOGO="$ROOT/assets/logo-karaoke-cmyk-transparent.png" KARAOKE_FONT=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$ROOT"/{models,tmp,work,reports,out} "$BATCH_API_DATA"
for path in "$ROOT"/.venv-zoom/lib/python3.11/site-packages/nvidia/*/lib; do
  if [[ -d "$path" ]]; then LD_LIBRARY_PATH="$path:${LD_LIBRARY_PATH:-}"; fi
done
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
if [[ -n ${K2_WAIT_URL:-} ]]; then
  # Let the LLM fit its weights first when possible. A slow/failed K2 startup
  # must not indefinitely block the primary karaoke service.
  .venv-zoom/bin/python - <<'WAIT_K2'
import os,time,urllib.request
end=time.monotonic()+int(os.getenv('K2_WAIT_SECONDS','300'))
while time.monotonic()<end:
    try:
        with urllib.request.urlopen(os.environ['K2_WAIT_URL'],timeout=3) as r:
            if r.status==200: break
    except OSError: pass
    time.sleep(3)
else: print('K2 not ready; starting karaoke independently.',flush=True)
WAIT_K2
fi
nvidia-smi
IFS=, read -ra gpu_ids <<< "$BATCH_GPU_DEVICES"
# Probe once before accepting jobs. In auto mode, use one consistent encoder
# for all workers, including recovered workspaces.
selected_encoder=$CLOUD_ENCODER
for gpu in "${gpu_ids[@]}"; do
  encoder=$(CUDA_VISIBLE_DEVICES="$gpu" .venv-zoom/bin/python -c 'import os; from batch_api.pipeline import select_encoder; print(select_encoder(dict(os.environ)))')
  if [[ "$encoder" == libx264 || "$selected_encoder" == auto ]]; then selected_encoder=$encoder; fi
  CUDA_VISIBLE_DEVICES="$gpu" .venv-zoom/bin/python -c 'import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0), torch.ones(1,device="cuda"))'
  CUDA_VISIBLE_DEVICES="$gpu" .venv-demucs/bin/python -c 'import torch,demucs; assert torch.cuda.is_available(); print(torch.ones(1,device="cuda"))'
  CUDA_VISIBLE_DEVICES="$gpu" batch_api/screen-python.sh -c 'import torch,onnxruntime; assert torch.cuda.is_available(); assert "CUDAExecutionProvider" in onnxruntime.get_available_providers(); print(torch.ones(1,device="cuda"))'
done
export CLOUD_ENCODER="$selected_encoder"
echo "[ENCODER] selected $CLOUD_ENCODER"
batch_api/screen-python.sh tools/check_content.py prepare --config "$CONTENT_CHECKER_CONFIG"
if [[ ${BATCH_PREPARE_MODELS:-0} == 1 ]]; then
  .venv-zoom/bin/python tools/prepare_models.py --no-freeze --standard-only
fi
exec .venv-zoom/bin/python -m uvicorn batch_api.app:app --host "${BATCH_API_HOST:-127.0.0.1}" --port "${BATCH_API_PORT:-8081}" --workers 1 --no-access-log
