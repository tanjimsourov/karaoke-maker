# Direct Windows-to-GPU karaoke REST API

This replaces the FTP transport for the new `batch_api` service. Legacy FTP tools are retained for compatibility, but the new service does not use them. This is a single-token, trusted-operator API, not a multi-tenant SaaS service.

## 1. Install on your existing Vast.ai instance

Use the current PyTorch (Vast) container with both RTX 5060 Ti GPUs. Upload/extract the updated source to a directory such as `/workspace/karaoke-maker-main`. From that directory, run:

```bash
bash install_vast_batch.sh
```

This installs isolated Python 3.11 CUDA environments, FFmpeg, content-screening dependencies, a private token and starts the existing-container REST service in the background. It does **not** run a nested Docker daemon. Startup includes a CUDA test and a real NVENC test encode on each selected GPU and downloads the pinned visual screening models; model downloads need working Internet and adequate disk. This script requires root/sudo and an Ubuntu/Debian-based image. Review logs before sending files:

```bash
tail -f batch-data/api.log
# in a separate terminal after startup:
curl --fail http://127.0.0.1:8081/health
nvidia-smi
```

The health endpoint must report `status: ok`, `gpu_devices: 2`, and `conversion_workers: 20` and `max_active_jobs: 20` by default. Check the actual logs for GPU preflight failures; health only establishes that startup completed, not a full successful conversion. The first job may download WhisperX/ASR/alignment/Demucs models. Keep `.env.batch-api` private; retrieve the token over SSH, do not paste it into shared logs or Git.

After an instance restart, start `bash batch_api/start.sh` from the project root. Configure Vast's on-start script or an existing process supervisor if unattended restart is required; the installer uses nohup and does not set up a reboot supervisor automatically. Stop the server gracefully with `kill -TERM "$(cat batch-data/api.pid)"` before changing worker settings; verify the old process has exited, then restart using `nohup bash batch_api/start.sh > batch-data/api.log 2>&1 < /dev/null & echo $! > batch-data/api.pid`.

## 2. Docker-capable Linux host / VM

On a host with a functioning Docker Engine, Compose v2 (supporting `gpus: all`), NVIDIA driver, Container Toolkit, and Python 3 installed, the one-line build/start command is:

```bash
bash install_gpu_batch.sh
```

It builds `Dockerfile.batch-api` (not `Dockerfile.gpu-batch`) and uses `docker-compose.batch-api.yml`. Model cache, job database, and review evidence use named volumes. CPU quota defaults to 30.72 CPU equivalents; the RAM ceiling defaults to 123,000,000,000 bytes. Override `BATCH_CPU_LIMIT` and `BATCH_RAM_LIMIT` for a different host. These are ceilings, not targets, and do not cap VRAM. Run `docker compose -f docker-compose.batch-api.yml logs -f` and inspect `ps` until healthy. The installer assumes the Docker GPU runtime is already configured; it does not reconfigure the host or install system-wide Docker. Do not execute it in the ordinary Vast container.

For a true custom Docker image on Vast, build on a Docker-capable host (`docker build -f Dockerfile.batch-api -t YOUR_REGISTRY/karaoke-rest:1 .`), push to a registry you control, and create a Vast custom image template for that image, with both GPUs, a dedicated random `BATCH_API_TOKEN`, the desired worker settings, and a private/TLS-protected service port. No image has been published by this patch. A custom image deployment has to be tested on the selected Vast machine.

## 3. Connect Windows securely

Use Vast's SSH connection information (host, user, external port), adding local forwarding. In PowerShell, keep this terminal open:

```powershell
ssh -N -L 8081:127.0.0.1:8081 -p <VAST_SSH_PORT> <USER>@<VAST_SSH_HOST>
```

This carries local HTTP through encrypted SSH. An arbitrary authorized client can instead call an HTTPS reverse proxy on your API host: use TLS, set an appropriate `BATCH_ALLOWED_HOSTS` value (comma-separated hostnames), and restrict network access. The service intentionally rejects unknown Host headers. Do not publish plaintext HTTP with a bearer token. For Docker-host proxy access, loopback publishing is the default; for an in-container reverse proxy explicitly configure networking. No TLS certificate, domain, or live Vast port mapping is provisioned by this patch.

In a second PowerShell terminal, from the repository directory containing `batch_api`:

```powershell
py -3.11 -m pip install requests
$env:KARAOKE_BATCH_API = 'http://127.0.0.1:8081'
$env:KARAOKE_BATCH_TOKEN = '<YOUR_PRIVATE_TOKEN>'
py -3.11 .\batch_api\client.py --parallel 20
```

The client already defaults to the two requested Windows folders. Alternatively configure them with command-line arguments:

```powershell
py -3.11 .\batch_api\client.py --parallel 20 --folder 'C:\Users\spicy\Documents\projects\smc\karaoke-git\pro\inputs\six-video-benchmark\folder1' --folder 'C:\Users\spicy\Documents\projects\smc\karaoke-git\pro\inputs\six-video-benchmark\folder2'
```

The client discovers direct-child MP4s in both folders, sends at most 20 jobs in flight across the two folders, and downloads each completed MP4 immediately. `folder1\song.mp4` becomes `folder1\karaoke\song_Karaoke.mp4`, and `folder2\song.mp4` becomes `folder2\karaoke\song_Karaoke.mp4`. Original files stay untouched. SHA256 and size are verified before publishing; existing unrelated outputs are never overwritten. Receipts in `.karaoke-state` provide restart recovery, evidence and a human-review-required marker. Rerun the same command after interruption; `--retry-failed` explicitly resubmits failed jobs after correcting the cause. This implementation is tested on Linux with synthetic files, not on the user's actual Windows machine.

## 4. Concurrency and capacity

Default: `BATCH_MAX_FILES=20`, `BATCH_GPU_DEVICES=0,1`, `BATCH_WORKERS_PER_GPU=10`, `KARAOKE_SERVER_THREADS=1`, `CLOUD_ENCODER=h264_nvenc`. There is one shared rolling client pool of 20 across all input folders. For example, 6 songs in folder1 and 19 in folder2 give an initial wave of 6 + 14, followed by the remaining 5 as slots become free. With fewer than 20 eligible songs, all are submitted immediately. A client slot is replenished after a song is saved and acknowledged (or an attempt fails). The server is capped at 20 active jobs; uploads and transfers, the last partial wave, failures and backpressure can temporarily reduce active processing.

Twenty workflow workers do not mean twenty simultaneous CUDA neural-model executions. Expensive GPU stages, including NVENC rendering, use one resource slot per GPU. Other pipeline stages can overlap. Content screening is isolated by GPU and by job; shared model weights are kept. The final encode and any required size-limit re-encode use `h264_nvenc` on the assigned visible GPU. No silent CPU video-encoder fallback is permitted. FFmpeg subtitle composition, some filters, audio and verification still use CPU. Startup fails if either configured GPU cannot perform a real NVENC test encode. On Vast, the container must already expose NVIDIA video driver libraries; setting an environment variable alone inside a running container cannot add missing driver mounts.

**Upgrade an existing installation:** stop its API gracefully, merge the patch, then run `bash batch_api/create_env.sh --max-throughput` from the project root. This updates only the five throughput/encoder settings and retains your existing private token and other settings. Restart the service using the command in section 1 (or rebuild/restart the Docker service on a Docker-capable host). Do not run both old and new API processes against the same data directory. An interrupted old job with incompatible saved conversion settings may need explicit retry; already-completed old outputs can be acknowledged after verified local save. Previously generated global screening reports are not removed automatically.

Twenty real jobs are not benchmarked on the two 16 GB GPUs. Monitor peak CPU, RAM, VRAM, NVENC and disk; if pressure causes failures, reduce `BATCH_WORKERS_PER_GPU` (e.g. to 2 or 1) without lowering the client pool. This does not cap VRAM or guarantee a fixed utilization percentage. The upload limit is 4 GiB/file and the server keeps a 20 GiB free-space admission reserve, not a hard quota on subprocess writes. Intermediate audio and video can be much larger than source files. A real-media pilot remains necessary.

## 4a. Immediate cleanup after verified delivery

The Windows client streams each completed MP4 to a temporary local file, verifies the output SHA256 and exact byte count, then publishes the file to its original folder's `karaoke` directory without overwriting another file. It saves its local receipt and posts the checksum and size to `POST /v1/jobs/{job_id}/ack`. Only then does the server record `cleanup_pending`, remove the UUID job workspace (input, output, stems, lyrics, rendering intermediates, job-local screening reports and logs), and return `status: delivered`, `cleanup_complete: true`. A small SQLite receipt remains for safe retries and idempotency; shared models, application configuration and other jobs are not deleted. Local original songs stay untouched.

Downloading alone never deletes the server files. Incorrect checksums/sizes or unauthenticated acknowledgements are rejected. If delivery or verification fails, the client does not acknowledge and the server retains completed output for retry. If acknowledgement/cleanup fails, rerunning the same local client retries it without uploading a verified local file again; pending cleanup is also retried on API startup. Unacknowledged completed jobs no longer expire automatically. Failed/needs-review jobs retain the existing seven-day startup retention behavior; monitor disk usage and review them. Acknowledgement trusts the authenticated client to report its local save honestly. Server-side cleanup is not a secure physical erase of the hosting provider's storage, backups or external logs.

Keep full review artifacts separately if needed before acknowledgement: only a small evidence summary is saved to the Windows state receipt; all job-local evidence is deleted after successful acknowledgement. This automatic delivery remains unreviewed.

## 5. REST contract

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Startup status and configured queue/worker count |
| POST | `/v1/jobs/upload` | Raw binary upload (Bearer, Content-Length, percent-encoded X-Filename, X-Input-SHA256 and Idempotency-Key; optional X-Source-Type, X-Language) |
| POST | `/v1/jobs` | Legacy multipart upload with `file`, optional `source_type`, `language` |
| GET | `/v1/jobs/{uuid}` | Job state, device, checksum, review status |
| GET | `/v1/jobs/{uuid}/output` | Completed MP4 only; 409 before completion, 410 after acknowledgement |
| POST | `/v1/jobs/{uuid}/ack` | Confirm saved output (`output_sha256`, `output_size`); remove only the delivered workspace |
| GET | `/v1/jobs/{uuid}/evidence` | Stage metrics and delivery-review summary when available |

All job operations require `Authorization: Bearer <token>`; the health endpoint contains no song names. `mp4` is the default, `mp3` creates MP4 with the repository background image, `zoom`/`singking` use screen import and require a fixed language (e.g. `--language da`). Each run selects one category. MP4 inputs are treated as normal music unless category is specified; automatic source-category recognition is not implemented.

## 6. Human review is not optional for a verified release

The repository's `docs/SONG_CATEGORIES_STEPS.pdf` specifies human lyrics and final audio/timing approval. The API uses the real `karaoke.py run --draft-export --verify-output --keep-work --parallel-stages` workflow and returns an automatically rendered **unreviewed** MP4, after automated checks and full audio/video decoding. The `_Karaoke.mp4` name is the requested delivery convention; it is not proof of human approval. A source flagged by screening or blocked by existing workflow checks fails or needs review instead of bypassing those checks. For verified publication follow the existing `lyrics-review`, `verify`, `approve` and `render` CLI workflow with actual human decisions before acknowledging delivery, or preserve a separate review workspace first. The automatic client deletes the server workspace upon acknowledgement. A remote review/approval UI and verified-final REST endpoint are not implemented. The standalone transparent lyric theme described in the separate VoxNova PDF is a distinct integration, not implemented by this transport migration.

See `KARAOKE_REST_AUDIT.md` for the original migration audit and `KARAOKE_V21_UPDATE.md` for the current changes and verification.

## Unified deployment (latest)
For the shared K2 + karaoke server, see `UNIFIED_DEPLOYMENT.md`; this supersedes older standalone API deployment commands.
