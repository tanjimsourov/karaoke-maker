#!/usr/bin/env bash
set -euo pipefail
[[ "$(. /etc/os-release && echo "$VERSION_ID")" == "22.04" ]] || { echo "Targets Ubuntu 22.04" >&2; exit 1; }
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg openssl
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#' | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list >/dev/null
sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker
nvidia-smi
sudo docker run --rm --gpus all nvidia/cuda:12.8.1-base-ubuntu22.04 nvidia-smi
cd "$(dirname "$0")"
if [[ ! -f .env.batch-api ]]; then
 printf 'BATCH_API_TOKEN=%s\nBATCH_MAX_UPLOAD_BYTES=4294967296\nBATCH_MAX_FILES=20\nBATCH_RETENTION_SECONDS=604800\n' "$(openssl rand -hex 32)" > .env.batch-api
 chmod 600 .env.batch-api
fi
mkdir -p batch-data docker-data/models docker-data/batch-work docker-data/batch-output
sudo docker compose -f docker-compose.batch-api.yml build
sudo docker compose -f docker-compose.batch-api.yml up -d
sudo docker compose -f docker-compose.batch-api.yml ps

