# Karaoke Batch API v2.1 - 20-worker GPU delivery and verified cleanup

## Changes from the previous REST patch

- Shared rolling 20-song client pool across folder1 and folder2, with independent result downloads and replenishment after a client finishes delivery. Default server profile: two GPUs, ten workflow workers per GPU, one CPU thread per worker. The pool is filled while eligible songs and capacity remain; the actual number of executing CUDA operations can be lower.
- Mandatory NVIDIA H.264 NVENC for the final video and any size-correction re-encode. The existing renderer uses the selected CUDA-visible device. Startup performs an actual test encode on each GPU and fails rather than silently choosing libx264. CPU filters, subtitles, audio and verification remain where needed. GPU stages (including rendering) share a one-slot guard per GPU to protect memory; twenty workflow workers are not twenty simultaneous model sessions.
- New authenticated `POST /v1/jobs/{job_id}/ack` with output SHA256 and byte length. The client acknowledges only after verifying and atomically publishing the local MP4. The API records cleanup_pending durably before deleting the job-specific workspace and retains only a SQLite receipt. Repeated acknowledgement is idempotent. Interrupted cleanup is retried by the client and on service startup. Unacknowledged completed jobs do not expire; failed/needs-review jobs retain the previous seven-day startup retention behavior.
- New jobs isolate screening reports, temporary files, logs, generated artifacts and inputs within their job workspace. Model weights and other jobs remain intact. Legacy reports from earlier versions outside job directories are not deleted automatically. The original local songs are never removed.
- `bash batch_api/create_env.sh --max-throughput` updates existing throughput settings while preserving the existing token, port and other settings. Fresh installs default to the new profile. Use the correct installer for the host (existing Vast container vs Docker-capable host).

## Verified evidence

Command: `python -m pytest -q batch_api tools/test_model_queue.py tools/test_cloud_gpu_queue.py tools/test_render_encoder.py`

Result: **36 passed, 2 dependency deprecation warnings**. Includes 20 overlapping simulated conversion workers on two devices, mixed folder replenishment, real local HTTP transfers of valid synthetic MP4 files, immediate deletion after correct acknowledgement, retention before acknowledgement, wrong receipt rejection, repeat acknowledgement, recovery after cleanup failure, preservation of shared model files, NVENC fail-closed startup probe logic and environment upgrade. The conversion model boundary is substituted in API tests; the test encode failure is simulated. These are not physical GPU benchmarks.

`python -m compileall -q batch_api tools/build_bowlnfun_karaoke.py tools/stage_metrics.py tools/output_size.py`: passed.

Shell scripts checked with `bash -n` (start, create_env, Vast installer, Docker installer): passed.

Full repository collection: `python -m pytest -q --collect-only` collected 366 tests but failed with 9 collection errors. Legacy `test_ftp.py` expects a missing hardcoded FTP config; eight modules require the missing PyAV dependency. Full suite is not green.

## Remaining checks and decisions

No NVIDIA GPU or Docker runtime is available in the verification environment. Actual Vast deployment, NVENC driver access, real CUDA inference, output quality, peak VRAM/RAM, sustained 20-song throughput and disk pressure are not certified. Run a representative pilot on the two RTX 5060 Ti GPUs and monitor the resources. The user requested maximum workflow concurrency, so the default is ten per GPU; reduce workers per GPU if necessary while retaining the 20-song client queue. The 20 GiB disk reserve is an admission check, not a hard quota on generated files.

The automatic API output is an unreviewed draft under the original project review policy. If full human review artifacts are required, preserve them separately before receipt acknowledgement. The client keeps only a small evidence summary. This cleanup is not secure physical erasure of storage or provider backups. See BATCH_API.md for exact installation, upgrade, SSH and Windows commands.
