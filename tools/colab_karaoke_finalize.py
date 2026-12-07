"""Colab cell: package completed samples with fonts and integrity metadata."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import zipfile

root = Path('/content/voxnova-karaoke')
output = root / 'out/transparent-audio'
config = json.loads((root / 'cloud-songs.json').read_text())
for song in config:
    folder = output / song['id']
    manifest = folder / 'manifest.json'
    assert manifest.exists(), 'Song not complete: ' + song['id']
    record = json.loads(manifest.read_text())
    for name, digest in record['files'].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest, name
    shutil.copyfile('/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf', folder / 'karaoke-font.ttf')
    record.update(songId=song['id'], audioUrl='karaoke.mp3',
                  lyrics={'format': 'ass', 'url': 'lyrics.ass'},
                  fontUrls=['karaoke-font.ttf'], lyricDelayMs=0)
    record['files']['karaoke-font.ttf'] = hashlib.sha256((folder / 'karaoke-font.ttf').read_bytes()).hexdigest()
    manifest.write_text(json.dumps(record, indent=2))
environment = {'compute': 'Colab CPU; GPU allocation refused by usage limit'}
for name in ('.venv-zoom', '.venv-demucs'):
    environment[name] = subprocess.check_output([str(root / name / 'bin/python'), '-m', 'pip', 'freeze'], text=True)
environment['ffmpeg'] = subprocess.check_output(['ffmpeg', '-version'], text=True).splitlines()[0]
(output / 'cloud-environment.json').write_text(json.dumps(environment, indent=2))
with zipfile.ZipFile(output / 'cloud-run-source.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
    for name in ('tools/colab_transparent_batch.py', 'tools/transparent_audio_player.html',
                 'tools/build_bowlnfun_karaoke.py', 'tools/zoom_local_pipeline.py',
                 'tools/colab_upgrade_danish.py',
                 'setup.py', 'requirements-zoom.txt', 'requirements-demucs.txt', 'cloud-songs.json'):
        archive.write(root / name, name)
archive = Path(shutil.make_archive(str(root / 'voxnova-transparent-results'), 'zip', output))
print('KARAOKE_RESULT_READY', json.dumps({'path': str(archive), 'bytes': archive.stat().st_size,
    'sha256': hashlib.sha256(archive.read_bytes()).hexdigest()}))
