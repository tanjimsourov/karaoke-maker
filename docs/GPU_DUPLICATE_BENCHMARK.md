# FTP duplicate-work policy and GPU benchmark

Enable `prefer_normalized: true` in the FTP JSON configuration. The queue prefers a nonempty exact-filename counterpart under the corresponding `normalization-mp4` or `normalization` subtree. It keeps distinct titles/mixes and never deletes sources. Recursive overlapping input roots are scheduled once. A normalized file still passes the normal source validation; filename correspondence is a scheduling preference, not proof of identical audio.

Completed-upload skips require the current output version, source fingerprint, and verified output/source checksums. Earlier unblurred outputs do not qualify for the `Blur v1` version.

Set `content_flag_action: "blur"` in the batch JSON to apply Jan's scene-blur policy independently of the host environment. The converter passes this policy to its child process.

Completed receipts also require a conversion-settings fingerprint. Changing the logo asset, background, countdown colour/style, highlight colour, model or other recorded rendering choices creates a new output filename and preserves the earlier MP4. Receipts missing a source checksum or settings fingerprint are not sufficient to skip conversion. The six December 2 benchmark outputs remain untouched; their older receipts do not establish compatibility with a changed recipe.

Monitor a running cloud test with:

```sh
python tools/gpu_benchmark_monitor.py --log /workspace/folder-run.log --output /workspace/monitor.json --seconds 7200
```

The monitor is read-only. Only `[COMPLETE + CLEANED]` events count as successful uploads. Rendering alone is not publication. Averages include the interval specified by `--started`; pass the rental creation epoch to include provisioning/model preparation. GPU measurements are instantaneous samples, not a guarantee that every stage runs on the GPU.

The December 2 FTP inventory contained 18,516 source MP4 paths, including 3,450 exact-named normalized counterparts; scheduling preference reduces this to 15,066 before verified completion skips. These are paths, not unique recordings. Fuzzy title deduplication is deliberately disabled.
