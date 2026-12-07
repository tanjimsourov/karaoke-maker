# GPU version: deployment and verification

Integrated project: `karaoke-git/pro`. Existing Windows/CPU Docker files remain usable.
No GPU instance has been purchased, provisioned or benchmarked by these changes.

## One Linux GPU host (pilot)

1. Use an NVIDIA GPU host with a compatible driver, Docker Engine, Compose supporting `gpus: all`, and NVIDIA Container Toolkit. Start with one GPU inference process and two CPU publishers. Budget resources across other applications; these defaults can consume 12 vCPUs and 32 GB RAM in addition to the OS/control services. A host with 64 GB RAM provides headroom. Confirm availability/prices with the provider; PDF rates/capacity are not contractual.
2. Copy/clone this branch to a persistent Linux disk. Do not use the Windows `D:` source paths on Linux. Keep `CLOUD_RUNTIME_DIR` on persistent storage (models, database, Redis journal and temporary scratch).
3. Copy `.env.gpu.example` to `.env.gpu`. Generate four **different** random hex secrets for JWT, administrator, PostgreSQL and Redis. Set your **private, existing** S3-compatible bucket, credentials, endpoint and region. Never commit `.env.gpu`. Restrict credentials to this bucket/prefix, enable encryption, backup and lifecycle policies. Configure CORS for the actual player origin so signed audio/font URLs work. Expire abandoned checkpoints after a suitable recovery window; never expire sources/published assets automatically.
4. Start from the project root:

```sh
sh tools/start_gpu.sh
```

Equivalent command:

```sh
docker compose --env-file .env.gpu -f compose.gpu.yml up --build -d
```

5. Verify actual GPU access in both inference environments, not just `nvidia-smi` on the host:

```sh
docker compose --env-file .env.gpu -f compose.gpu.yml exec gpu-worker /app/.venv-zoom/bin/python -m cloud.cli preflight
docker compose --env-file .env.gpu -f compose.gpu.yml logs -f gpu-worker cpu-worker dispatcher
```

The image uses CUDA PyTorch in **both** isolated environments. Missing CUDA fails explicitly rather than silently switching to CPU. Builds cannot prove runtime GPU access. First use still downloads model weights; subsequent runs reuse `/app/models`. Pure Python dependencies are cached in Docker image layers, not reinstalled for each song. Model versions/hardware are recorded per completed job. Use `CLOUD_ENCODER=h264_nvenc` only after confirming NVENC works; it accelerates encoding, not every video filter.

## Submit songs and publish back to FTP

Set `KARAOKE_LOGO` to the selected logo's path inside the container, for example `/app/assets/logo-karaoke-cmyk-transparent.png`. Include custom logos under `assets` before building. Both deployment files use this setting. Increase `CLOUD_RECIPE_REVISION` when changing it so completed songs are not reused with the old design.

The API binds only to `127.0.0.1:8099`; use a TLS reverse proxy for remote access. Do not expose database or broker ports publicly. `POST /v1/jobs` requires `X-Admin-Key`; submission is idempotent for the tenant, source checksum and complete conversion recipe. Source object keys must be under `sources/<tenant>/`. Request fields: tenant_id, source_key, source_sha256, title, artist, language, source_type (`mp3`, `mp4`, `zoom`, `singking`), delivery (`mp4`, `stream`, `both`), model (`htdemucs`, `htdemucs_ft`) and optional matched lyrics_key/lyrics_sha256. OpenAPI is served at `/docs`.

For existing FTP libraries, copy `config/ftp-gpu.example.json` to a private config, set the actual host/port/source folder/tenant/language/type. Set `KARAOKE_FTP_USER`, `KARAOKE_FTP_PASSWORD`, `CLOUD_API_URL` and the cloud environment variables in the GPU host's shell. Run in the project environment (or an attached terminal in the GPU container):

```sh
.venv-zoom/bin/python -m cloud.ftp_bridge --config config/ftp-gpu.private.json
```

The bridge downloads a source, verifies/upload-checks it to S3, submits a durable job, waits for completed cloud publication, downloads the verified MP4 and uses the **existing FTP uploader** to publish by temporary name plus verified rename to `<source-parent>/karaoke`. It verifies actual source/output hashes before skipping on the next run. Keep `source_type` correct: Zoom/Sing King reuse their karaoke backing and measured screen highlights; they do not run unnecessary music separation/ASR. Background/logo/countdown use the existing renderer. Sources with unusable timing/audio can fail after bounded retries; they are not falsely marked completed.

Run the bridge under a persistent shell session such as tmux. Killing the bridge does not cancel cloud jobs: re-running finds the same job and finishes FTP publication. FTP receipts are small durable resume records. Do not configure blanket deletion of completion records/database; that would destroy reliable skipping and recovery. Each source's temporary local files are removed after processing, including errors.

## Endpoint/player access

Set `CLOUD_ENDPOINT_SECRET` in the control service environment (32+ random characters; do not pass the secret as a command-line argument). Then:

```sh
docker compose --env-file .env.gpu -f compose.gpu.yml exec -e CLOUD_ENDPOINT_SECRET api python -m cloud.cli endpoint --tenant pilot --endpoint room01 --license-days 30
```

Open `/player` through your HTTPS API origin. Authenticate the licensed endpoint; tokens expire after one hour and revoked/expired licenses are checked on every request. The player uses the audio element as its master clock for play/pause/seeking/buffering/speed changes; it loads the selected song's manifest and preloads selected images/fonts. Lyrics are transparent DOM text, so no WebM alpha dependency exists. MP4 output still includes burned-in lyrics as before. Signed URLs expire after 15 minutes; reload a manifest to renew. Do not put administrator credentials in the player. Set a real endpoint secret in the shell before the command above.

## Multiple GPU nodes

The central host keeps PostgreSQL, Redis, API and dispatcher. Remote workers use `compose.worker.yml` instead of `compose.gpu.yml`, with `CLOUD_DATABASE_URL` and `CLOUD_BROKER_URL` set to reachable **private** VPN addresses. Use the same absolute `/scratch` path and the same code/image revision on all nodes; each node has its own local scratch/model cache. S3 checkpoints transfer GPU-stage results to any CPU worker. Configure authenticated WireGuard/private networking at host level, with only required peers allowed to reach PostgreSQL 5432 and Redis 6379. Keep Flower/Grafana private if you deploy them. Do not use the runbook's `StrictHostKeyChecking=no` or assume a host's localhost tunnel is a container's localhost.

Some Vast.ai rentals are containers without permission to run Docker. Do not try to start a nested Docker daemon without provider support. On those rentals, use a Docker-capable host/template, or run the existing `tools/cloud_ftp_workspace.py setup --compute cuda` to prepare native Python 3.11 environments, install `requirements-cloud.txt` in `.venv-zoom`, then run Celery workers against the private control host. All models/checkpoints must be on persistent mounted storage. Never buy/change accounts or work around service quotas automatically.

## Recovery, cleanup and monitoring

- Successful publication saves checkpoint-deletion work in PostgreSQL in the same transaction as the completed song. Storage outages retain that deletion request; the dispatcher retries up to 20 due requests per cycle with backoff from one minute to one hour. It never reprocesses the completed song to retry cleanup. Keep the dispatcher running until pending cleanup is drained. `python -m cloud.cli init-db` creates the new `pending_cleanup` table on existing deployments; Compose runs this initialization before its workers start.

- Database job leases renew while a worker is alive. Expired leases are redispatched; at most three attempts per stage are allowed. GPU completion creates a checked S3 checkpoint before scratch deletion. CPU completion uploads/checks every asset, commits catalog/completion atomically, then removes the checkpoint and local song scratch. Sources, model caches, final outputs and minimal durable records are preserved.
- Failed jobs remain visible with a bounded error category. Retry explicitly after fixing the input/config: `python -m cloud.cli retry --job JOB_ID`. Do not silently publish audio/lyrics that failed validation.
- `/metrics` requires `X-Admin-Key` and exposes job status counts for Prometheus. `/health` checks the database. Worker console logs rotate at 10 MB x 2; scratch is not the audit log. Add Grafana/alerts for failed jobs, stale leases, scratch capacity and throughput using the metrics endpoint. Back up PostgreSQL and test restore before a commercial rollout.
- Before stopping billable nodes: stop ingestion, wait for database jobs to complete (or verify durable checkpoints), drain Celery workers, verify stored object counts/hashes, back up the database, then terminate the rental in its console. Stopping a container does not terminate the GPU rental or necessarily stop storage billing.

## Performance acceptance

```sh
docker compose --env-file .env.gpu -f compose.gpu.yml exec api python -m cloud.cli benchmark
```

Run a representative pilot with actual full songs, not a tiny clip. Report hardware, duration, model, quality checks, per-file job latency, median/p95, total batch wall time and songs/hour. FTP bridge receipts also record end-to-end time including download/upload. Warm cache and existing-output skips must be reported separately from fresh inference. GPU slots default to **one inference job per GPU**; raise only after measuring VRAM. Five simultaneous GPU jobs can cause OOM or lower throughput.

**3–4 seconds per full video is an unproven target, not an implemented guarantee.** Average cluster throughput (for example one completed track every few seconds across many nodes) is different from single-track latency. The PDFs' 350k-track, cost and completion-time estimates must be validated with a pilot. Streaming avoids MP4 rendering; full MP4 creation includes decoding, filters, subtitles, encoding, integrity checks and transfers.

## Exact limitations before production sign-off

Local tests cover HTTP/DB authorization, idempotency, leases, retries, checksums/archive safety, two-pass FFmpeg mastering and browser playback-clock behavior. They do not certify real CUDA/Docker/S3/FTP deployment, 350k-track capacity, Windows/Android playback, corrected automatic lyrics or listening quality. Linguistic syllable boundaries are inferred from dictionary patterns against measured character times; where those are unavailable the manifest explicitly falls back to word timing. Singer parts use supplied lyric labels, not an invented automatic singer detector. Beat tracking is available; downbeat/bar identity is not assumed for unknown meter. Semantic correctness and studio-grade instrument preservation cannot be established by a volume check. The existing full-song quality review requirements still apply.

## End-user environment options and commands

Copy `.env.gpu.example` to `.env.gpu` and fill the secrets and storage fields once.
Authentication is mandatory. Never put filled credentials into Git.

| Feature | Environment options |
| --- | --- |
| Queue and workers | `CPU_WORKERS`, `CLOUD_THREADS`, `GPU_WORKER_CPUS`, `GPU_WORKER_MEMORY`, `CPU_WORKER_CPUS`, `CPU_WORKER_MEMORY`. GPU inference concurrency stays one per worker to avoid competing model allocations. |
| API and authentication | `CLOUD_JWT_SECRET`, `CLOUD_ADMIN_SECRET`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`. Issue endpoint licenses with `cloud.cli`; the player requires endpoint login. |
| Storage | `CLOUD_BUCKET`, `CLOUD_S3_ENDPOINT`, `AWS_DEFAULT_REGION`, AWS credentials, `CLOUD_RUNTIME_DIR`. Models and scratch are persistent host mounts; published assets use private S3 storage. |
| FTP batch | `COMPOSE_PROFILES=ftp`, FTP host/user/password/TLS, `CLOUD_FTP_FOLDER`, `CLOUD_FTP_EXTENSIONS`, `CLOUD_FTP_SOURCE_TYPE`, `CLOUD_FTP_LANGUAGE`, `CLOUD_FTP_MODEL`, `CLOUD_FTP_WORKERS`. Blank profile starts API/workers without FTP submissions. |
| Transparent player | `CLOUD_PLAYER_ENABLED=true` serves `/player`; false disables that page. The player uses timed transparent text over selectable themes. FTP MP4s are flattened videos; transparent playback uses the separate stream assets. |
| Video rendering | `CLOUD_BACKGROUND`, `CLOUD_ENCODER`, `CLOUD_THREADS`. |

First start/code update, on the GPU host:

```sh
python tools/run_cloud.py start --build
```

Subsequent start reuses built images:

```sh
python tools/run_cloud.py start
python tools/run_cloud.py logs
python tools/run_cloud.py status
```

The launcher also accepts `--env-file /path/to/settings.env`. Docker must be installed and connected to the intended GPU host. This command starts services; it does not provision a GPU or storage bucket.

With FTP enabled, the batch recursively discovers the configured extensions, excludes output folders, submits durable jobs, and uploads each MP4 beside its source in `karaoke`. Completion receipts are retained to verify and skip matching source/output bytes on later runs. Failed songs do not stop other submissions; the batch exits with code 2 if any fail. Re-run the batch to retry publication; exhausted conversion retries require the documented failed-job retry command. Temporary FTP downloads are removed after each attempt. Durable database records and published assets remain for resume/player operation.

The FTP bridge waits up to one minute for the API at startup. For a completed/exited FTP batch, `start` runs it again. Do not start duplicate deployments for the same source folder.

Job submission and status polling retry transport failures and temporary HTTP errors up to four attempts, with 2/4/8-second delays. Authentication and validation failures stop immediately. Repeated submissions use the API's existing job identity rather than creating a second conversion. After retries are exhausted, rerun the bridge to resume publication.

When changing logo assets, backgrounds, countdown settings or content-screening policy, increase `CLOUD_RECIPE_REVISION` before restarting the deployment. For JSON FTP configuration, set `recipe_revision` instead. This revision is included in both the FTP completion receipt and API job identity, so old completed jobs are not reused for the new recipe. Previous published videos remain preserved. Finish the current batch before changing worker settings.


## Jan's latest content-checker and library documents

The GPU image includes a separate `.venv-screen`: PyTorch 2.10 / torchvision 0.25 (CUDA 12.8), transformers 4.55.4, GPU ONNX Runtime and NudeNet 3.4.2. The init-models service prepares the pinned Qwen and NudeNet files before workers start; the persistent models directory is reused. Use an Ampere-or-newer GPU supporting BF16 for this checker. A T4 is not the target for the BF16 checker.

Video conversion invokes the existing content gate; unavailable models or failed scans do not silently pass. Audit reports persist under cloud-runtime/reports and the shared scratch lock serializes scans. These are audit records, not disposable render files. Music-library analysis remains a separate workflow: see docs/CONTENT_LIBRARY_ANALYSIS.md and docker-compose.content-checker.yml. Running analysis does not automatically convert the library.

Vast.ai: use a host where Docker and NVIDIA Container Toolkit are available for Compose. A rented container without nested-Docker support cannot run this Compose stack directly; use the provided worker image with a private external control plane instead. Do not expose PostgreSQL or Redis publicly.

Verification here covers unit/integration tests without a rented GPU. Actual CUDA inference, model downloads, FTP credentials and full-song quality still require a pilot on the selected host. Neither 3?4 seconds per song nor 350,000 songs in 14 days is established by these code changes.

## Retry isolation

Each worker claim uses a separate scratch directory and S3 attempt prefix. A late worker cannot overwrite a newer attempt's assets or delete its work. Checkpoints record their workspace root; restore validates archive entries and relocates internal paths before CPU rendering. Completed GPU stages are reused by the CPU stage. Keep the database, object store and model cache for resume; per-attempt scratch is disposable.

Checkpoint archives from before workspace-root metadata was introduced are not guaranteed compatible with this release. Drain existing jobs before upgrading, or explicitly retry incompatible jobs from their source.
