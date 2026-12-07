# Cold-clone launch verification

## Changes

- Root `start` launcher reads an existing private secret or prompts once (hidden), writes mode 0600, and invokes the existing installer from the project directory.
- Git and Docker ignore rules preserve source, non-secret defaults, assets and deployment definitions while excluding secrets, local completion ledgers and generated runtime data.
- 24% K2 VRAM fit target, 8 threads and unchanged high reasoning/Q6_K/context. Existing CPU/RAM quotas remain 24% K2 and 73% karaoke with 3% reserve.
- 20 active song workflows (10 workers on each GPU). Separate per-device heavy-stage and NVENC pools: GPU 0 has 2/2; GPU 1 has 1/1 alongside K2. Free-memory admission thresholds and timeout remain active. These are best-effort upper bounds, not hardware-enforced GPU partitions.
- Gateway Compose healthcheck verifies both authenticated HTTPS readiness routes.
- Latest client CSV update and previous privacy, acknowledgement and cleanup code retained.

## Evidence from this environment

A temporary local Git repository was created and cloned (no remote or production repo was modified). 474 tracked files were present in that clone, including all 28 audited essential paths and all local COPY sources for the three unified Dockerfiles. No private runtime files were staged. The following command passed in that clone:

```
python -m pytest -q test_launch_ready.py test_two_file_update.py batch_api unified tools/test_model_queue.py tools/test_cloud_gpu_queue.py --disable-warnings
```

Result: **54 passed, 2 warnings**. The warnings originate from existing dependencies/tests; their details were suppressed in the recorded run. The initial focused run reproduced six regressions; the updated focused suite passed all eight tests. GPU stage concurrency tests and model fit tests use local test doubles. HTTPS tests run against local nginx and mock backends. No actual GPU processing or Docker build was run because neither a GPU nor a Docker daemon is available in this environment. Real Vast.ai port availability, CUDA model loading, memory peaks, throughput, and long-running stability remain unverified. GPU usage depends on actual requests. Do not promise 97% constant utilization or exact fractional GPU limits.
