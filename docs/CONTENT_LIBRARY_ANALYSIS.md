# Content library analysis

Implemented in `pro`, using the supplied `SMC_Unified_GPU_Music_Library_Code.zip` reference. The existing karaoke workflow still screens videos before conversion. Library analysis is a separate command and does not perform vocal separation or render videos.

## Configure and run

1. Use an isolated Python 3.11/3.12 GPU environment. Install FFmpeg and ffprobe on PATH. The supplied Linux setup is `tools/library_analysis/install_gpu.sh`; it records resolved dependencies. Do not use that environment to replace the karaoke environments.
2. Edit `config/library-analysis.json`: source_folder, output_folder and temp_folder. Paths are relative to this config file. Reports must be outside the input tree. Models use the existing `pro/models` directory.
3. Run with the GPU environment's Python:

```text
python tools/analyze_library.py prepare
python tools/analyze_library.py run --check
python tools/analyze_library.py run --limit 25
python tools/analyze_library.py run
```

Repeat the last command to resume. Completed matching stages are reused. `--retry-errors` allows another attempt at failed stages. `--verify-hashes` detects same-size/same-timestamp source replacements. `--batch 1` selects one reporting group; omit it to process the entire inventory.

Multiple GPUs:

```text
python tools/analyze_library.py multi-gpu --gpus 0,1
python tools/analyze_library.py multi-gpu --merge-only
```

One process owns each GPU and loads its models once. Separate worker databases are merged. Changing GPU count preserves completed work. No model download occurs during inference. Qwen's supplied GPU backend requires BF16 support; verify actual hardware with preflight, not just the GPU name in a browser.

Optional music metadata: set `music.enabled` to true before `prepare`. CLAP suggestions and audio measurements do not certify lyrical safety or replace curated metadata. Music analysis is disabled by default to avoid unnecessary work for content-only scans.

## Results and review

Reports contain `catalog.jsonl`, `unified_review.csv`, `unified_review.xlsx`, `summary.json`, `review_template.csv` and resumable `progress.sqlite3`. Temporary extracted audio is deleted after each analysis. Keep reports/database for resume and review provenance.

```text
python tools/analyze_library.py run --import-reviews path/to/reviews.csv
```

AI flags are ORANGE_REVIEW. RED_CONFIRMED requires a recorded human decision. No sampled finding means UNVERIFIED_NO_FLAG, not approved. Missing/failed coverage is INCOMPLETE. Only technically complete and fully reviewed records can become GREEN_REVIEWED/playback_eligible. Review imports require reviewer, reason, policy and full review scope.

The Local Hero ranking example is `tools/library_analysis/rank_hitlist.py`; it exports eligible candidates from catalog and usage CSV. It does not connect to a live Local Hero API.

## Scope and validation

The PDF's visual sampling, denser rechecks, evidence retention, resumable per-stage results, reporting, review decisions and multi-GPU orchestration are present. Shared visual detection lives in `tools/content_checker/visual.py`.

Automatic contextual abuse/consent/age or audio-lyric safety certification is not implemented. The browser documents describe additional room booking, device playback, UI and recording systems: these are separate integrations, not completed by this analyzer.

Control-flow tests use fake detectors. They do not establish ML accuracy, real GPU throughput, or production acceptance. Run representative GPU pilot clips before the full library. The 5-6 week schedule and rental budget in the planning document are operational plans, not measured performance guarantees.
