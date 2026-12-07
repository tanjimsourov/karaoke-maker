# Local Batch Conversion API

`batch_api/` is an authenticated upload-only REST service for local MP4 conversion. Client paths are never accepted. Each upload receives a UUID workspace and runs through the existing `karaoke.py run` workflow with `background: original`, preserving the source video background. One GPU job runs at a time. SQLite stores durable job status; completed and failed job files are removed at startup after the seven-day default retention.

## GPU server (Ubuntu 22.04)

Install and verify a supported NVIDIA host driver (`nvidia-smi`) first. From this directory run `sudo bash install_gpu_batch.sh`. The script installs Docker Engine/Compose and NVIDIA Container Toolkit, validates GPU passthrough, generates private `.env.batch-api`, builds the GPU image, and starts the API. It builds `Dockerfile.gpu-batch` with CUDA-enabled PyTorch.

The default API bind is loopback (`127.0.0.1:8081`). For remote use, provide HTTPS through a TLS reverse proxy and set `BATCH_API_BIND=0.0.0.0` only when host firewall rules permit access solely through that proxy/client network. Do not expose unauthenticated/plain HTTP publicly. The token is generated into `.env.batch-api`; keep it private.

## Windows client

Install requests with `py -m pip install requests`. Set `KARAOKE_BATCH_API` to the HTTPS URL and `KARAOKE_BATCH_TOKEN` to the generated token. Run `py pro\batch_api\client.py` from the repository root. It uploads MP4 files directly inside `pro\inputs\six-video-benchmark\folder1` and `folder2`, polls each job, and downloads to the matching `karaoke` subfolder. Sources are untouched; output is named `<source>_Karaoke.mp4`.

Endpoints: `POST /v1/jobs` (multipart field `file`), authenticated `GET /v1/jobs/{uuid}`, authenticated `GET /v1/jobs/{uuid}/output`. Public `GET /health` reveals no job details. Defaults cap uploads at 4 GiB and active jobs at 20; configure `BATCH_MAX_UPLOAD_BYTES`, `BATCH_MAX_FILES`, and `BATCH_RETENTION_SECONDS` in `.env.batch-api`.
