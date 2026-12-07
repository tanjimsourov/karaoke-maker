# Cloud transparent lyric samples

`tools/opera_colab_control.py` connects to an already running Opera debugging
endpoint (default `http://127.0.0.1:9224`). It never starts a profile or browser.
Only the tab matching `--url-fragment` is edited; ambiguous matches stop.
The desktop machine handles scripts and transfers only. All audio separation,
transcription, alignment and rendering run on the Colab host.

Current cloud project: `/content/voxnova-karaoke` in the separate scratchpad.
GPU allocation was refused by Colab's usage limit. These samples use its CPU
runtime, with isolated Python 3.11 environments and cached open models.

Prepared songs:

- Nicklas Sahl — New Eyes (English)
- Mille — lyver for min dagbog (Danish)

Run the saved status cell through the existing browser connection:

```powershell
python tools/opera_colab_control.py --url-fragment "empty.ipynb?authuser=3" --cell tools/colab_karaoke_status.py
```

The notebook executes the cell asynchronously. Read its output afterwards:

```powershell
python tools/opera_colab_control.py --url-fragment "empty.ipynb?authuser=3"
```

Cloud outputs are under `out/transparent-audio/<song>/`:

- `karaoke.mp3`: processed instrumental audio with the same intro offset as lyrics.
- `lyrics.ass`: existing renderer's text, positions, outline and colour sweep.
- `lyrics-transparent.webm`: VP9 alpha overlay, without a baked background.
- `player.html`: local browser demo, pairing audio/overlay with a selectable theme.
- `transparency-check.json`: decoded alpha-channel samples.
- `manifest.json`: output hashes, timing and completion information.

All lyric inference is automatic; checksum and alpha checks are not listening or
lyric-accuracy approval. Original source files and existing project outputs are
preserved. Colab files can disappear on runtime expiry. The final ZIP is
`/content/voxnova-karaoke/voxnova-transparent-results.zip`; retrieve it before
the runtime expires. No Google Drive backup is made automatically.

The cloud batch uses the existing separation, audio checks, transcription and
alignment stages. The renderer's optional `--ass-only` mode generates exactly
the same styled ASS before video encoding. Its default MP4 path is unchanged.
The cloud batch then encodes the transparent lyric surface and the synchronized
instrumental independently, avoiding a redundant background MP4 render. The
first song's original ASS checksum is compared after this switch.

The Danish sample received an additional `large-v3-turbo` transcription pass.
`tools/colab_upgrade_danish.py` preserves the previous transcript, reuses the
separated audio, and lets the normal alignment binding invalidate old timings.
It never marks automatic lyrics as human-approved. The existing CPU runtime is
used after Colab's GPU usage-limit refusal; accounts are not switched to bypass it.
