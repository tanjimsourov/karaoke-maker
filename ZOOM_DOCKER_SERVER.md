# Zoom-only Docker service

Deploy the contents of this `pro` folder to
`D:\editorBackend\zoom_converter` on the Windows server. Build from that
directory; the server does not need the sibling `zoom_converter` project.

The service reads MP4 files from
`D:\Application\Website\ftpPrivate\Karaoke\Zoom` and writes completed MP4s
to `D:\editorBackend\zoom_converter\out`. It uses Zoom screen OCR and measured
colour sweeps, the original source audio, a four-line orange lyric layout,
the Bowl'n'Fun logo, and a ten-second countdown. Demucs separation and vocal
transcription are skipped for Zoom mode. The separate general-purpose content
checker is disabled in this Zoom-only service, so it does not require its
NudeNet and Qwen model weights. The Zoom OCR and output branding checks remain
in the pipeline.

Create the output and runtime directories once:

```powershell
cd D:\editorBackend\zoom_converter
@('out','docker-data\models','docker-data\work','docker-data\tmp') |
  ForEach-Object { New-Item -ItemType Directory -Force $_ | Out-Null }
```

Build and start the dedicated Zoom service:

```powershell
docker compose -f compose.zoom.yml build
docker compose -f compose.zoom.yml up -d
docker compose -f compose.zoom.yml logs -f
```

It scans for new MP4s every 60 seconds and waits until each file is at least
30 seconds old. The container accepts only `KARAOKE_SOURCE_TYPE=zoom`. Its
source mount is read-only. The output is a separate Windows folder mounted at
`/media/karaoke` inside the container, matching the batch worker's required
output layout without placing exports among the source files.

Downloaded model caches are in `docker-data\models`; work and temporary files
are in `docker-data\work` and `docker-data\tmp`. RapidOCR's packaged ONNX
weights are part of the image. Docker Desktop's own image/build cache is
managed separately by Docker.

After a completed MP4 is published and its checksum checked, per-song work is
deleted. Failed or review-needed Zoom work remains for investigation. Small
status receipts stay in `out\.karaoke-status` so successful songs are skipped
on later scans. `automatic` mode publishes a test export without claiming a
human lyric/timing review; inspect the output before treating it as final.

The default `white-blue` profile matches the three supplied Zoom examples.
The included background is a still image. Reproducing the moving background
in the supplied STOR MAND output sample requires its clean source video; that
background is not present in the three Zoom inputs.

Stop the service with:

```powershell
docker compose -f compose.zoom.yml down
```
