# SMC unified GPU music library batch

One launch processes the complete configured music-video library. `batch_size: 1000` only assigns reporting groups. It does not stop processing at 1,000. Start with one process per NVIDIA GPU; the launcher supports one or several GPUs.

## What is implemented

- Shared persistent inventory, SHA-256 media identity, deterministic worker partitions and saved per-stage results.
- Real FFprobe metadata and FFmpeg mono 48 kHz audio extraction, with temporary audio removed after music analysis.
- Local NudeNet CUDA inference and a local Qwen2.5-VL-7B CUDA adapter for visible fighting and graphic injury or weapon attacks.
- Automatic denser checks of flagged visual windows, preservation of first-pass evidence, and explicit incomplete coverage.
- Librosa acoustic measurements and CLAP ranked candidates for genre, subgenre, mood, perceived energy, danceability, vocals and instruments.
- One combined JSONL catalog, CSV and colored Excel review report.
- Hash-bound human review import and an illustrative Local Hero hitlist ranking script.

This is a runnable developer reference, not a deployed or accuracy-validated service. The included control-flow tests use fake classifiers; actual GPU inference, Windows/Linux deployment compatibility and model accuracy must be tested on your server. The taxonomy is a proposal, not a claim to reproduce an existing Local Hero taxonomy or API.

## Main deployment

Use the planned NVIDIA workstation/server with 24–32 GB VRAM per GPU. Ubuntu 24.04 with Python 3.11 or 3.12 is the main example. The Qwen adapter requires the selected GPU to pass PyTorch's BF16 support check and keeps the model on that GPU without CPU offload. Start with one worker per GPU. Qwen, CLAP and NudeNet share that worker's card; leave VRAM headroom and measure peak allocation. Do not increase worker count merely because more videos exist.

Mount the existing Windows video folder read-only as `/mnt/musicfiles`, or set that path to an existing read-only local copy. `D:\Application\musicfiles` is the Windows source location, not a valid Linux path. Keep output databases and scratch on local writable storage outside the source tree. The sample does not automatically copy videos to local SSD, mount a share, set up drivers or change server permissions.

## Install and prepare

1. Have the server administrator install a compatible NVIDIA driver, Python with venv, FFmpeg/ffprobe and libsndfile. Verify `nvidia-smi`, `ffmpeg -version` and `ffprobe -version`.
2. Run `bash install_gpu.sh` from this directory. The script installs the published Torch 2.10.0 / torchvision 0.25.0 CUDA 12.8 reference pair, Transformers 4.55.4 and a CUDA 12 family of ONNX Runtime. These are a proposed compatible baseline, not a claimed fully tested lockfile. Record and freeze `deployment-resolved.txt` after the real GPU pilot. NudeNet is installed with `--no-deps` to avoid installing both CPU and GPU ONNX Runtime distributions into the same environment.
3. Edit `config.json`: source/output/temp directories, GPU settings, sampling and policy. The defaults scan MP4 recursively. Add `.mp3` to `extensions` for audio-only analysis; visuals then report not applicable.
4. Run `.venv/bin/python prepare_models.py`. This explicit setup step downloads model weights and writes `model_manifest.json`. It records immutable Hugging Face revisions and file hashes. Resolve the actual NudeNet code and weight license before deployment; see THIRD_PARTY_NOTES.md. No music/video is uploaded. The batch does not contact model services.

The Qwen repository is roughly 16.6 GB on disk; CLAP and dependencies require additional disk and runtime memory. The source library's storage is separate. Models are not bundled in this ZIP.

## Run

```bash
# Inventory without model inference
.venv/bin/python gpu_dispatch.py --gpus 0,1 --scan-only

# Validate local model loading on both cards
.venv/bin/python gpu_dispatch.py --gpus 0,1 --check

# Representative pilot: at most 25 pending unique media per card
.venv/bin/python gpu_dispatch.py --gpus 0,1 --limit-per-gpu 25

# All remaining configured media, without a total-count limit
.venv/bin/python gpu_dispatch.py --gpus 0,1
```

For a one-GPU server use `--gpus 0`. `bash run_all.sh 0,1` runs the two-card full job. The first inventory hashes new files and can take time. Later runs reuse hashes when size and modification time are unchanged. `--verify-hashes` forces full source hashing and detects content replacements that retain those file attributes.

Each GPU is isolated with `CUDA_VISIBLE_DEVICES`. Inside a worker it is logical `cuda:0`. The launcher hashes the inventory once; workers ingest a shared manifest and check source size/time. Completed stage results are skipped when media identity, source code, model files, dependencies, configuration and taxonomy signatures match. New or changed files are processed on the next launch. This is an on-demand scan, not a background folder watcher or scheduled task.

Use `Ctrl+C` to stop. Saved stages survive. Rerun the same command to resume. A failed stage is retried up to `max_attempts`; `--retry-errors` permits another attempt. After repairing infrastructure, rerun rather than changing a failure into a clean result. `--merge-only` rebuilds the master report from saved worker records. A completed launcher can still contain item-level errors: inspect `summary.json` and the report before publishing.

The sample assigns files by hash rather than a dynamic queue. Long videos may cause uneven end-of-run GPU utilization. A production PostgreSQL queue with leases/heartbeats can improve balancing; it is not implemented here. SQLite databases must remain on local storage. The launcher does not run several writers against one database.

## Results and review

At the configured output directory:

- `catalog.jsonl`: full machine-readable results and timestamps, one active source path per line.
- `unified_review.xlsx` and `unified_review.csv`: combined human review and music summary.
- `summary.json`: current result counts, including unfinished or failed items.
- `review_template.csv`: blank decisions for copying to a separate review file; this generated template is replaced on export.
- `progress.sqlite3`: master inventory, saved stage records, reviews and audit history.
- `workers/worker_XX/`: individual progress databases, logs and worker configuration.

Copy `review_template.csv` to `reviewed.csv`, retain only the rows you have actually reviewed, and fill the required fields. Never edit the generated template in place. Decisions are `APPROVED`, `CONFIRMED_EXPLICIT` or `PENDING`; reviewer, reason, scope and current policy are required. For an approved MP4 the scope must be `full_video_and_audio`; for MP3 it must be `full_audio`.

```bash
.venv/bin/python gpu_dispatch.py --gpus 0,1 --import-reviews reviewed.csv
```

The import verifies the actual source SHA-256 and writes an audit entry. `RED_CONFIRMED` requires a human confirmed-explicit decision. A model flag is orange even with a high score. `UNVERIFIED_NO_FLAG` does not mean safe. `INCOMPLETE` includes pending, failed, truncated or missing analyses. Only matching, complete and fully reviewed `GREEN_REVIEWED` records set `playback_eligible=true` in this reference policy. The color code is accompanied by text, so meaning is not dependent on color alone.

The visual model prompts are sampled, single-image triage. They do not establish contextual abuse, consent, legality, age, events between samples, or absence of unsuitable material. Orange second-pass analysis is a denser automated check, not independent human confirmation. Automatic lyrics/transcription checks are not implemented. Full human review covers those remaining context/audio questions under this example release policy.

## Local Hero example

Use `catalog.jsonl` to map results into the real Local Hero database. The package does not invent a Local Hero network endpoint. Map the media SHA-256 to the existing Local Hero track/version ID, and keep alternate edits/remixes separate. Existing curated genre assignments should remain separate from the AI suggestions; this reference does not update or overwrite your live catalog.

The included `taxonomy.json` is explicitly `proposal-1`. CLAP cosine scores are uncalibrated rankings, not probabilities. Three energy labels mean ranked alternatives, not three simultaneously assigned energy values. Country, language, release year, recording identifiers and popularity need trusted catalog/usage sources. Musical key and automatic lyric explicitness are deliberately null/not implemented.

Export actual Local Hero usage for one common reporting period as `asset_id,requests,plays,skips`, and save the real export as `usage.csv` beside these scripts. `examples/usage.csv` demonstrates the format with synthetic hashes and counts; do not use those counts as real usage. Generate a candidate hitlist only after importing reviews:

```bash
.venv/bin/python rank_hitlist.py \
  --catalog /srv/smc-analysis/catalog.jsonl \
  --usage usage.csv --out hitlist.csv --limit 50 \
  --genre pop --min-bpm 90 --max-bpm 135
```

The example filters approved playback eligibility and complete music analysis first, then ranks using illustrative request and non-skip components. Missing usage remains unknown; it is not fabricated. The actual Local Hero production algorithm, venue rules, artist repetition limits and accepted taxonomy must be mapped before replacement of live hitlists.

## Testing and capacity

```bash
.venv/bin/python -m unittest discover -s tests -v
```

The unit/integration checks verify restart behavior, failed-stage isolation, actual FFmpeg extraction, review gates, source changes, partitioning and aggregation. They do not verify AI accuracy. Measure a representative 50–100-video pilot on the selected server, including short cuts, longer videos, dark/strobed scenes, dance/swimwear, staged fighting, confirmed examples and diverse musical styles. Record successful full records per wall-clock hour, peak VRAM, CPU/disk load, retries, false negatives, false positives and human review volume. Do not reuse karaoke vocal-removal timings for this different workload.

For 35,000 videos, calendar hours equal `35000 / (measured_server_items_per_productive_hour * availability)`. Use the measured total across all GPUs once; do not multiply by GPU count again. Manual review labor is separate. Do not run a second heavy karaoke pipeline on the same GPUs during the initial benchmark.
