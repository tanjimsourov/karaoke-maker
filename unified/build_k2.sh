#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
ref=${K2_LLAMA_REF:-b11454}
dir=${K2_LLAMA_SOURCE:-$PWD/unified-runtime/llama.cpp}
mkdir -p "$(dirname "$dir")"
if [[ ! -d "$dir/.git" ]]; then
  git clone --depth 1 --branch "$ref" https://github.com/ggml-org/llama.cpp.git "$dir"
else
  [[ $(git -C "$dir" describe --tags --exact-match HEAD 2>/dev/null || true) == "$ref" ]] || { echo "Existing llama.cpp checkout is not $ref; move it aside or select its exact release" >&2; exit 1; }
fi
arch=${K2_CUDA_ARCH:-86}
[[ "$arch" =~ ^[0-9]+$ ]] || { echo 'Invalid K2_CUDA_ARCH' >&2; exit 1; }
# Remove only generated UI assets from previous attempts; API-only server.
rm -rf -- "$dir/build/tools/ui/dist"
cmake -S "$dir" -B "$dir/build" -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="$arch" -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF
cmake --build "$dir/build" --config Release --target llama-server -j "${K2_BUILD_JOBS:-8}"
"$dir/build/bin/llama-server" --version
