# GPU deployment runbook (Docker)

Local code is deployment-ready. This runbook maps the snapshot of the live
Vast.ai RTX 3090 rental (`deployment/gpu-snapshot-2026-12-06/`, gitignored
because `scripts/batch_loop.sh` contains plaintext FTP credentials) to the
three supported deployment paths.

## Snapshot contents (41 files, from root@144.202.86.188:50341)

- `config/` - full remote `config/` (30 files). The live `ftp-gpu.private.json`
  (updated 2026-12-06 17:37) has been synced into `config/ftp-gpu.private.json`:
  `prefer_normalized: true`, `limit: 10`, tenant `pilot`,
  input folder `/Basic & More Danish/MP4`. `config/templates/` and
  `config/mucki-model-karaoke/` were already identical locally and were not
  re-downloaded.
- `scripts/` - `batch_loop.sh` (live batch loop, exports FTP credentials and
  restarts `tools/ftp_cloud_batch.py` every 30 s), `run_waves.sh`,
  `supervisor.sh`, `supervisor2.sh`. These exist only on the rental.
- `env/` - remote `.env` (GPU runtime + Docker server settings,
  `CONTENT_FLAG_ACTION=blur`, `KARAOKE_DELIVERY_MODE=automatic`) and
  `.env.docker` (Windows-D: host-dir variant). Both are credential-free;
  secrets live in env vars only.

## Path A - full cloud stack (compose.gpu.yml)

For a Docker-capable GPU host running the whole control plane.

1. Copy the repo to the host; `.env.gpu` is already generated locally (2026-12-07):
   five distinct random service secrets (`CLOUD_JWT_SECRET`, `CLOUD_ADMIN_SECRET`,
   `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `CLOUD_ENDPOINT_SECRET`), the FTP
   bridge profile with the live credentials and settings, and runtime style
   variables matching the rental. The only empty block is S3 storage
   (`CLOUD_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`): fill it with
   a private bucket when using the cloud stack's storage service. The live FTP
   batch path (Path C and the bridge's local mode) does not need it.
   `.env.secrets` holds the FTP credentials for native/local tools.
2. Start: `docker compose --env-file .env.gpu -f compose.gpu.yml up --build -d`
   Services: postgres, redis, init-db, init-storage, init-models
   (content-checker prepare), api, dispatcher (celery -Q control),
   gpu-worker, cpu-worker, ftp-bridge (enable with `COMPOSE_PROFILES=ftp`).
4. Administer with `python -m cloud.cli` (`init-db`, `endpoint`, `preflight`,
   `usage`); monitor with `compose.monitoring.yml` (Prometheus, Grafana,
   Flower).

## Path B - worker-only against an external control plane (compose.worker.yml)

For renting pure GPU capacity while the control plane runs elsewhere.

1. Same repo + `.env.gpu` pointing `CLOUD_DATABASE_URL`/broker/storage at the
   remote control plane.
2. `docker compose -f compose.worker.yml up -d --build`
   Services: init-storage, init-models, gpu-worker, cpu-worker.

## Path C - Vast.ai native (no nested Docker; this is what runs today)

Many Vast.ai containers cannot run Docker (see docs/GPU_INSTALLATION.md).
The live rental uses the native fallback:

1. `python tools/cloud_ftp_workspace.py setup --compute cuda` - creates
   `.venv-zoom`/`.venv-demucs`, installs `requirements-cloud.txt`.
2. Export the FTP credentials from `.env.secrets`
   (`KARAOKE_FTP_USER`/`KARAOKE_FTP_PASSWORD`) and copy
   `config/ftp-gpu.private.json`.
3. Run the loop: `bash batch_loop.sh` -> `tools/ftp_cloud_batch.py
   --config config/ftp-gpu.private.json` with `--automatic-export
   --parallel-stages --keep-work` per song.
4. Verify first that the rental supports Docker
   (`docker info`); if yes, prefer Path B.

## Secrets handling

- Tracked files never contain credentials (`.env`, `*.example.json` are clean).
- Gitignored on purpose: `.env.gpu`, `.env.local`, `.env.secrets`,
  `config/ftp-gpu.private.json`, `deployment/gpu-snapshot-*/`.
- FTP credentials exist in three places only: `.env.secrets` and `.env.gpu`
  (local, gitignored), the rental's `batch_loop.sh` exports, and your password
  manager.

## Live deployment reference (2026-12-06)

Host: `ssh -i ~/.ssh/vast_karaoke -p 50341 root@144.202.86.188`
(container `81b3740d5a32`, RTX 3090 24 GB, 12 days up, running Path C with
2 concurrent jobs: `Agnes Obel - Fuel to Fire` and `Alan Walker vs Coldplay -
Hymn For The Weekend [Remix]`, `--automatic-export --parallel-stages`).
