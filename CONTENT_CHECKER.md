# Content checker

Implemented from `26-11/abuse content checker.pdf` and its accompanying
`SMC_Unified_GPU_Music_Library_Code.zip`. The supplied visual adapters are
preserved in `tools/content_checker/visual.py`; see THIRD_PARTY_NOTES.md there.
Music genre analysis and LocalHero ranking are outside this checker.

## Setup (separate environment)

The current configuration uses NF4 loading for Qwen on 16 GB GPUs and requires
bitsandbytes. The Vast pilot exercised CUDA inference at approximately 7.6 GB
VRAM after the full-precision model ran out of memory. This is runtime evidence,
not a model-accuracy certification. Set `visual.violence.quantization` to `none`
only when sufficient GPU memory is available.

Flagged files remain blocked under the supplied document's review policy.
Automatic removal/replacement of scenes is not implemented by that document.
The additional user-selected `CONTENT_FLAG_ACTION=blur` mode now obscures
flagged intervals with four seconds of padding on either side. It uses a
separate video background, preserving the original audio reference and lyric
timeline. Incomplete scans and reviewer rejections still block conversion.
This treats detected intervals only; sampled detection cannot establish that
every unsuitable scene was found. Existing published videos are preserved.
The FTP converter now forwards `encoder` (or `CLOUD_ENCODER`) into the render
job; the GPU environment example selects `auto`, which tests actual NVENC
encoding and reports a CPU encoder fallback when the host rejects NVENC.
Explicit `h264_nvenc` remains available to require hardware encoding.

Use Python 3.11 and a CUDA GPU supporting BF16 with enough VRAM for the
Qwen2.5-VL 7B model plus NudeNet and inference. This supplied backend does not
support T4 BF16. CUDA inference ran in the Vast pilot; detection accuracy and
the full conversion/delivery workflow are not yet certified by that result.
Install a CUDA-compatible PyTorch build for your GPU before the other packages.

```powershell
py -3.11 -m venv .venv-content
& .\.venv-content\Scripts\python.exe -m pip install torch torchvision
& .\.venv-content\Scripts\python.exe -m pip install -r tools/requirements-content-checker.txt
& .\.venv-content\Scripts\python.exe -m pip install --no-deps nudenet==3.4.2
& .\.venv-content\Scripts\python.exe tools/check_content.py prepare
$env:CONTENT_CHECKER_PYTHON = (Resolve-Path .\.venv-content\Scripts\python.exe).Path
```

FFprobe must be on PATH (the project's FFmpeg tools folder can supply it), or
set its full path in `config/content-checker.json`. Model preparation explicitly
downloads the pinned Qwen revision and copies NudeNet's packaged weights into
`models/`. Scans use local models only. Preparation must finish before conversion.
Do not mix CPU ONNX Runtime and GPU ONNX Runtime in this environment.

## Run

```powershell
& .\.venv-content\Scripts\python.exe tools/check_content.py scan --source "D:\Videos"
```

Recursively checks MP4, MKV, MOV, AVI and WebM. Models load once for the batch.
Each file saves an atomic JSON report immediately. Rerun the same command to
reuse completed results; errors retry on the next run. Source bytes, model
bytes, configuration and checker code changes invalidate the cache.
One invocation per report directory is recommended; use separate configurations
and report directories for separate GPU workers.

Reports: `reports/content-checker/` (JSON per source/recipe, CSV, Excel).
Frames are not saved. Reports contain requested/decoded timestamps, categories,
sampling coverage and denser second-pass findings. A negative second pass does
not erase a first-pass flag. Interrupted reports are regenerated from saved JSON
when the batch is rerun.

The canonical `karaoke.py` / `tools/workflow.py` entry point screens video
sources before run, separation, preview and rendering. This includes music
videos and the shared Zoom/Sing King workflow, including server jobs using
that entry point. Existing unrelated local changes were preserved.
Missing models, invalid media, detector errors, disabled capabilities and partial
coverage block processing. Exit 0 permits processing; 2 means blocked/review;
1 means configuration/setup failure.

Default `block_flags` permits unflagged sampled videos, explicitly NOT certified
safe. `review_all` requires a recorded reviewer decision for every video.
Audio-only inputs continue through their existing workflow and are not
automatically certified: the PDF's visual checker
does not implement contextual abuse or offensive-lyrics classification.

The existing CPU Docker image does not install these GPU dependencies.
Do not deploy this gate to that image until its checker environment and models
are provisioned: missing dependencies/models deliberately block video jobs.

## Review a flag

After viewing the actual video and report:

```powershell
& .\.venv-content\Scripts\python.exe tools/check_content.py review --report "reports/content-checker/REPORT-ID.json" --decision approved --reviewer "Your name" --note "Reviewed full video"
```

Use `rejected` for confirmed unsuitable content. Decisions bind to source and
model/configuration identity; technical failures cannot be approved away.
Excel red means rejected by a reviewer, orange means unreviewed/candidate,
green means reviewer-approved. Automatic detections never become confirmed red.

## Verification

```powershell
python -m unittest discover -s tools -p test_content_checker.py -v
```

Tests cover cache reuse/invalidation, failed decoding, blocking policies,
sample coverage and malformed violence answers. Real GPU inference, model
accuracy and end-to-end media conversion still require a representative pilot.
No claim is made that sampled frames detect every unsafe scene.

## Deployment additions

The library checker has an isolated GPU image. It does not change or restart
other Compose projects. Set CONTENT_SOURCE_DIR, CONTENT_MODELS_DIR,
CONTENT_REPORTS_DIR and CONTENT_TEMP_DIR to dedicated directories before running.
Source media is mounted read-only; models and results persist on those mounts.

```powershell
docker compose -f docker-compose.content-checker.yml build
docker compose -f docker-compose.content-checker.yml run --rm content-checker prepare
docker compose -f docker-compose.content-checker.yml run --rm content-checker run --check
docker compose -f docker-compose.content-checker.yml run --rm content-checker run
```

The default `up` command performs preflight only. Start the batch explicitly with
`run` as above. Use `run --retry-errors` to retry exhausted items deliberately.
Partial and failed stages never count as completed. Batch exit 2 means at least
one processed item remains incomplete; exit 1 means a fatal setup error.

For conversion on a host with an installed checker environment, set
CONTENT_CHECKER_PYTHON to that environment's Python executable and
CONTENT_CHECKER_CONFIG to the absolute checker JSON path. The existing CPU
conversion image needs its own GPU checker provisioning before deployment;
the separate library image alone does not supply dependencies to that image.

CONTENT_CHECKER_TIMEOUT_SECONDS defaults to 7200. CONTENT_CHECKER_LOCK_DIR
selects the shared lock directory (default tmp/content-checker-locks). Conversion
entry points serialize screening to avoid competing model loads. Use the same
lock directory for processes on the same host. Independent machines need their
own assigned queues; a local lock is not a distributed lock.

```powershell
& .\.venv-content\Scripts\python.exe tools/content_checker_doctor.py --load-models
```

Before production: test the actual GPU image, a labelled set of safe and flagged
clips, corrupt inputs, interruption/resume, and output permissions. Measure missed
flags and false alarms separately. Keep the small report database for resume and
review evidence; temporary decoded media can be removed. Never delete sources or
model caches as part of per-song cleanup. No GPU accuracy claim follows from unit
tests or a successful model load.
