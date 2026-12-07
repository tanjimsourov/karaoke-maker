"""Colab cell: validate and download one completed song once."""
import hashlib
import json
from pathlib import Path
import shutil
from google.colab import files

root = Path('/content/voxnova-karaoke')
slug = globals().get('_karaoke_download_id', 'nicklas-new-eyes')
assert slug in {x['id'] for x in json.loads((root / 'cloud-songs.json').read_text())}
folder = root / 'out/transparent-audio' / slug
manifest = json.loads((folder / 'manifest.json').read_text())
for name, digest in manifest['files'].items():
    assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest, name
(root / 'exports').mkdir(exist_ok=True)
archive = Path(shutil.make_archive(str(root / 'exports' / slug), 'zip', folder.parent, slug))
print('KARAOKE_DOWNLOAD', json.dumps({'song': slug, 'bytes': archive.stat().st_size,
    'sha256': hashlib.sha256(archive.read_bytes()).hexdigest()}))
files.download(str(archive))
