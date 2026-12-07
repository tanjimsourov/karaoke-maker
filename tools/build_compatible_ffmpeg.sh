#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq build-essential pkg-config nasm libass-dev libx264-dev
build_dir="${FFMPEG_BUILD_DIR:-/workspace/ffmpeg-build}"
install_dir="${FFMPEG_PREFIX:-/workspace/ffmpeg-compatible}"
mkdir -p "$build_dir"
cd "$build_dir"
curl -fL --retry 2 https://github.com/FFmpeg/nv-codec-headers/archive/refs/tags/n13.0.19.0.tar.gz -o headers.tgz
tar -xf headers.tgz
make -C nv-codec-headers-n13.0.19.0 install
curl -fL --retry 2 https://ffmpeg.org/releases/ffmpeg-7.1.1.tar.xz -o ffmpeg.tar.xz
tar -xf ffmpeg.tar.xz
cd ffmpeg-7.1.1
./configure --prefix="$install_dir" --enable-gpl --enable-libx264 --enable-libass --enable-nvenc --disable-doc --disable-debug --disable-ffplay
make -j"${FFMPEG_BUILD_JOBS:-6}"
make install
"$install_dir/bin/ffmpeg" -v error -f lavfi -i color=size=1920x1080:rate=25 -t 1 -c:v h264_nvenc -f null -
echo NVENC_COMPATIBLE_OK
