#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${UNIFIED_API_KEY:?Configure the shared private API key}"
export CUDA_DEVICE_ORDER=PCI_BUS_ID
model_dir=${K2_MODEL_DIR:-$PWD/models/k2}
mkdir -p "$model_dir"
model="$model_dir/K2-Horizon-7B-Q6_K.gguf"
sha=0af878fe5db053fa63de4a92cb5bd4c1ffc0d09c93de9e1d9c7c19dda1112282
if [[ ! -f "$model" ]]; then
  curl -fL --retry 5 --retry-delay 3 --connect-timeout 30 --continue-at - \
    -o "$model.part" 'https://huggingface.co/IFM/K2-Horizon-7B-GGUF/resolve/main/K2-Horizon-7B-Q6_K.gguf'
  printf '%s  %s\n' "$sha" "$model.part" | sha256sum -c -
  mv "$model.part" "$model"
else
  printf '%s  %s\n' "$sha" "$model" | sha256sum -c -
fi
server=${K2_LLAMA_SERVER:-$PWD/unified-runtime/llama.cpp/build/bin/llama-server}
[[ -x "$server" ]] || { echo 'llama-server missing; run the build script' >&2; exit 1; }
# The fit margin is a model-loading estimate, not an enforced CUDA memory partition.
# NVIDIA driver can still allocate additional memory during inference.
help=$("$server" --help 2>&1)
for flag in --fit-target --fit-ctx --reasoning-effort --no-kv-offload --log-disable --no-cache-prompt --cache-ram --no-slots; do
  grep -q -- "$flag" <<< "$help" || { echo "llama-server release does not support $flag" >&2; exit 1; }
done
# Fit against 24% of the total VRAM of the allocated GPUs, not a fixed
# 9500-MiB reserve from the previous deployment. nvidia-smi reports MiB.
# Use PCI bus order, then a GPU UUID to select exactly the intended device.
# This is a loading-time target, not a hard VRAM/compute partition. A busy
# device must have enough room for the full budget; the supervisor retries.
# The existing Compose/native CPU and RAM ceilings are not changed here.
command -v nvidia-smi >/dev/null || { echo 'nvidia-smi required for the VRAM budget' >&2; exit 1; }
inventory=$(nvidia-smi --query-gpu=pci.bus_id,uuid,memory.total,memory.free --format=csv,noheader,nounits)
mapfile -t devices < <(printf '%s\n' "$inventory" | LC_ALL=C sort -t, -k1,1)
[[ ${#devices[@]} -ge 1 ]] || { echo 'No allocated GPUs found' >&2; exit 1; }
gpu=${K2_GPU_DEVICE:-0}
[[ "$gpu" =~ ^(0|[1-9][0-9]*)$ && "$gpu" -lt ${#devices[@]} ]] || { echo 'K2_GPU_DEVICE out of range' >&2; exit 1; }
total_vram=0
selected_free=0
selected_uuid=''
for i in "${!devices[@]}"; do
  IFS=, read -r bus uuid total free <<< "${devices[$i]}"
  uuid=${uuid//[[:space:]]/}; total=${total//[[:space:]]/}; free=${free//[[:space:]]/}
  [[ "$uuid" == GPU-* && "$total" =~ ^[0-9]+$ && "$free" =~ ^[0-9]+$ ]] || { echo 'Invalid NVIDIA VRAM inventory' >&2; exit 1; }
  (( total > 0 && free <= total )) || { echo 'Invalid NVIDIA VRAM values' >&2; exit 1; }
  total_vram=$((total_vram + total))
  if [[ "$i" == "$gpu" ]]; then selected_free=$free; selected_uuid=$uuid; fi
done
percent=${K2_VRAM_PERCENT:-24}
[[ "$percent" =~ ^[0-9]+$ && "$percent" -ge 1 && "$percent" -le 24 ]] || { echo 'K2_VRAM_PERCENT must be 1..24' >&2; exit 1; }
budget_mib=$((total_vram * percent / 100))
# --fit-target is a margin against CURRENT free memory, not total memory.
# Leave at least 512 MiB additional headroom on the selected card. Do not
# silently shrink the configured budget when karaoke is already busy.
if (( selected_free < budget_mib + 512 )); then
  echo 'Insufficient free VRAM for the full K2 budget and safety margin; retry when available' >&2
  exit 1
fi
fit_margin=$((selected_free - budget_mib))
export CUDA_VISIBLE_DEVICES="$selected_uuid"
# Eight threads can use the full existing 7.68-vCPU quota when enforced;
# respect the actual CPU availability. Without delegated quotas this is
# best effort, not an exact 24% CPU limit. Never down-quantize the Q6 weights.
threads=${K2_THREADS:-8}
[[ "$threads" =~ ^[1-9][0-9]*$ ]] || { echo 'Invalid K2_THREADS' >&2; exit 1; }
if (( threads > $(nproc) )); then threads=$(nproc); fi
export OMP_NUM_THREADS="$threads"
# CPU KV cache preserves the context budget and frees VRAM for model layers.
secretfile="$model_dir/.api-key"
umask 077
printf '%s\n' "$UNIFIED_API_KEY" > "$secretfile"
chmod 600 "$secretfile"
exec "$server" -m "$model" --alias k2-horizon --host "${K2_HOST:-127.0.0.1}" --port "${K2_PORT:-8090}" \
  --api-key-file "$secretfile" --n-gpu-layers auto --fit on --fit-target "$fit_margin" \
  --fit-ctx "${K2_CONTEXT:-40960}" --ctx-size "${K2_CONTEXT:-40960}" --no-kv-offload \
  --threads "$threads" --threads-batch "$threads" --parallel 1 \
  --batch-size 128 --ubatch-size 64 --reasoning-effort high --temp 1.0 --top-p 0.95 --n-predict "${K2_MAX_TOKENS:-32768}" \
  --log-disable --no-cache-prompt --cache-ram 0 --no-slots
