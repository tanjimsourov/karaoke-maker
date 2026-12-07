"""Cloud-only stronger Danish ASR, preserving separation and prior transcript."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path('/content/voxnova-karaoke')


def main():
    if not ROOT.is_dir():
        raise RuntimeError('This repair runs only in the prepared Colab runtime')
    record = {'pid': int(os.environ['KARAOKE_PREVIOUS_PID'])}
    for _ in range(900):
        stat = Path('/proc') / str(record['pid']) / 'stat'
        if not stat.exists() or stat.read_text().split()[2] == 'Z':
            break
        time.sleep(1)
    else:
        raise RuntimeError('Existing cloud export has not finished; nothing changed')
    sys.path.insert(0, str(ROOT / 'tools'))
    from workflow import normalize, context
    import local_karaoke
    job = json.loads((ROOT / 'cloud-mille-dagbog.json').read_text())
    normalized, folder = normalize(job, ROOT)
    cfg = context(normalized, folder)
    backup = folder / 'before-strong-danish'
    backup.mkdir(exist_ok=False)
    for name in ('transcript.json', 'transcript.whisper.json'):
        path = folder / name
        if path.exists():
            path.rename(backup / name)
    delivery = ROOT / 'out/transparent-audio/mille-dagbog'
    if (delivery / 'manifest.json').exists():
        (delivery / 'manifest.json').rename(backup / 'prior-manifest.json')
    cfg['transcription_model'] = 'large-v3-turbo'
    cfg['transcription_threads'] = 2
    print('[STRONG DANISH ASR START]', flush=True)
    local_karaoke.transcribe(cfg, folder)
    (folder / 'transcription-upgrade.json').write_text(json.dumps({
        'model': 'large-v3-turbo', 'automatic_lyrics': True,
        'previous_transcript': str(backup), 'listening_verified': False}))
    print('[STRONG DANISH ASR COMPLETE]', flush=True)
    subprocess.run([sys.executable, '-u', 'tools/colab_transparent_batch.py'],
                   cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
