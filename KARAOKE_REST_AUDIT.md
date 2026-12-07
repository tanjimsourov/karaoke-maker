# Karaoke REST migration — engineering verification report

## Verdict

**PARTIAL / not certified production-ready.** Reviewed executable source, installation files and the three PDF guides, not the embedded DOCX alone. The direct upload/queue/download transport is implemented and tested locally. Actual CUDA model loading, video/content screening, ASR, stem separation, full 20-real-song GPU throughput, crash recovery under real rendering, and human-reviewed final export are unverified. No deployment, purchase, remote access or publishing was performed.

## Original gaps and repairs

| Priority | Original evidence | Change |
|---|---|---|
| Critical | `batch_api/app.py` single conversion worker; `batch_api/client.py` serial upload/poll | Shared 20-job client pool; durable transactional queue; GPU-assigned conversion workers (2 default, configurable 20). |
| High | `karaoke_api/process_job.py` imported FTP transport; legacy converter automatic draft export and empty audio retry alternatives | `batch_api/pipeline.py` isolated from FTP; retains actual existing workflow, bounded htdemucs_ft retry, review flags, evidence. |
| High | `Dockerfile.batch-api` omitted separate content checker runtime; old shell installer installed Docker daemon and systemd | Shared dependency/start scripts include screening, GPU preflight; separate in-container and host-Docker installation paths. |
| High | `tools/branding_guard.py` requested 8 OCR resource slots but `tools/model_queue.py` permits 1–6 | Configurable OCR pool, default 2. |
| High | PDF requires actual human lyric and final approval | Unreviewed MP4 only. Existing local approval/render CLI is preserved; remote manual review and verified delivery remain missing. |
| Medium | Weak restart/duplicate upload handling and server paths | SHA256, streamed transport, idempotency, per-job UUID directories, SQLite recovery, secure default binding and authorization. |
| Medium | Original `batch_api/test_app.py` contained an indentation error; old client collision test did not exercise real input files | Replaced broken tests, added public REST and real HTTP transport checks. |
| Medium | Docker host bind mounts may not be writable by the unprivileged container user | Named volumes; app-owned paths; actual Docker build/runtime still needs testing. |

## PDF requirements mapping

Source: `docs/SONG_CATEGORIES_STEPS.pdf`, four categories (normal MP4, MP3, Zoom, SingKing), 15-stage sequence. Mapping below is code inspection, not evidence of actual GPU execution.

| Step | Wiring / remaining condition |
|---|---|
| 1. Preflight | Startup CUDA probes, media job normalization; full representative preflight unverified. |
| 2. Video content screening | Existing `tools/content_gate.py` + `tools/check_content.py`, isolated CUDA dependencies, fail closed; actual models not loaded here. MP3 skips video screening. |
| 3. Source audit | Existing `tools/screen_source.py` for Zoom/SingKing. |
| 4. Separation | Existing Demucs path for ordinary music; screen recordings bypass. |
| 5. Audio QC and bounded retry | `audio_quality` settings include htdemucs_ft alternative for normal music. |
| 6. Lyrics acquisition | Existing WhisperX or screen OCR path; actual accuracy untested. |
| 7. Human lyric correction/review | Not automated or fabricated; CLI remains. |
| 8. Word alignment / frozen import | Existing workflow, selected source category. |
| 9. Timing check | Existing workflow calls timing validation. |
| 10. Branding guard and re-scan | Existing guard, corrected OCR slot count, final output scan. |
| 11. Font/translation review | Existing workflow checks glyph coverage and translation review. Automatic translation not requested/configured. |
| 12. Audio comparison audit | Existing music-only audit. |
| 13. Preview render | Existing renderer, draft MP4, full FFmpeg decode and strict size ceiling on delivery. |
| 14. Human final approval | Missing in REST; existing CLI requires listened/checked lyrics/reviewed audio/reviewed timing and bound verification decisions. |
| 15. Verified final render/export | Existing CLI after approval, not an automatic REST outcome. REST returns unreviewed MP4 and evidence. |

`Google_Colab_Karaoke_Processing_Guide.pdf`: isolated dependency installation and stage evidence are wired; real 10–20-song pilot, GPU timings, player playback, actual resume and reproducible CUDA install remain required. `VoxNova_Transparent_Lyrics_MP3_Implementation_Guide.pdf`: transparent synchronized lyric overlay/player integration is separate from converting MP3 to an MP4 with a background; not claimed as implemented.

## Verification evidence

Local environment: Linux Python 3.13, CPU-only PyTorch, FFmpeg present; no Docker daemon/CLI or NVIDIA runtime; PyAV (`av`) missing. Tests use the actual REST service and client with a controlled stand-in converter where full neural processing is required. Real HTTP and real FFmpeg decode were exercised with synthetic audio/video, not actual songs. See `batch_api/test_app.py`, `batch_api/test_client.py`, `batch_api/test_deployment_contract.py`.

- `python -m pytest -q batch_api --disable-warnings`: 15 passed (2 warnings). Tests include 20 overlapping simulated conversion workers with ten assignments per GPU, first completed result downloadable before the rest finish, queue capacity, idempotency, Unicode, unsafe paths, input/output corruption, restart recovery, real HTTP folder routing, verified local rerun, deployment source contract.
- Selected existing tests (`tools/test_model_queue.py`, `tools/test_cloud_gpu_queue.py`, `tools/test_render_encoder.py`, `tools/test_delivery_verification.py`, `tools/test_screen_karaoke_workflow.py`): 23 passed, 5 failed because `av` is unavailable (two parameterized subfailures included). Adding `test_output_size.py` blocks collection on `av`.
- Repository full suite: 9 collection errors: legacy `test_ftp.py` hardcodes `/workspace/pro/config/ftp-gpu.h100.json`; eight other modules require unavailable PyAV. No live FTP test was intentionally performed. Do not interpret 15 focused passing tests as a green full suite.
- Dockerfile, Compose, Bash scripts: source-level verification only, with shell syntax/YAML checks; actual image build and dependency resolution not executed.

## Deployment gates before 24/7 use

1. Start service on both actual GPUs and inspect CUDA/model preparation logs. Verify content checker, CUDA provider, and runtime libraries. Never disable the content gate to get a green test.
2. Process one authorized representative MP4 through all automated stages, inspect source/preview and verification evidence, listen and verify lyrics, timestamps, branding, and file limits; confirm local playback.
3. Repeat for each required category and language (especially Zoom/SingKing OCR and font coverage).
4. Test a real interrupted upload, server restart during conversion and local download restart. Check disk usage and long-term cleanup; preserve human review evidence.
5. Run 20 real songs at one worker/GPU, then increase workers incrementally. Measure throughput, peak VRAM, allocated RAM, CPU, disk, temperature and failure rate. A 20-job queue is different from 20 concurrent inference operations; no 96% GPU/VRAM hard limit exists on these cards.
6. Configure TLS or SSH tunnel, safe token handling, trusted hosts, monitored process restart, and durable backup. No credentials, domain, remote VPS access or public deployment were provided. Approval and verified final REST endpoint remain release blockers if automatic human-approved publication is required.

## Scope and decisions

Preserve source music processing and legacy FTP code, switch only the new service to HTTP. Default safer worker count: 2, user-selectable 20 workflows. Do not falsely mark draft MP4 as approved. Configure both requested Windows paths and a 20-task client pool. No model/quality change or guaranteed throughput claimed. Data plugin settings request returned an internal error; engineering verification used actual local code/tests and Codex engineering guardrails / Superpowers instructions. No independent Data-plugin analysis result was obtained.
