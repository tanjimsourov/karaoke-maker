"""Notebook cell: isolated cloud setup and resumable background batch."""
import json
import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

root = Path('/content/voxnova-karaoke')
root.mkdir(exist_ok=True)
archive = Path('/content/voxnova-cloud-input.zip')
identity = root / 'upload.sha256'
archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
if identity.exists():
    assert identity.read_text() == archive_sha, 'Different source upload; use a separate cloud folder'
elif (root / 'karaoke.py').exists():
    raise FileExistsError('Existing cloud project preserved. Resume its batch instead of overwriting its code.')
else:
    with zipfile.ZipFile(archive) as z:
        assert all(not Path(n).is_absolute() and '..' not in Path(n).parts for n in z.namelist())
        z.extractall(root)
    identity.write_text(archive_sha)
gpu = subprocess.run(['nvidia-smi'], capture_output=True).returncode == 0 if shutil.which('nvidia-smi') else False
script = root / 'bootstrap.sh'
script.write_text('''set -eu
cd /content/voxnova-karaoke
python -m pip install -q uv
python -m uv python install 3.11
command -v ffmpeg
export KARAOKE_FONT=/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf
python -m uv run --python 3.11 python setup.py __CUDA_SETUP__
export KARAOKE_DEVICE=__DEVICE__
export KARAOKE_MODEL_DIR=/content/voxnova-karaoke/models
export KARAOKE_LOGO=/content/voxnova-karaoke/assets/logo-karaoke-cmyk-transparent.png
export KARAOKE_DEMUCS_PYTHON=/content/voxnova-karaoke/.venv-demucs/bin/python
export KARAOKE_FFMPEG_THREADS=2
export KARAOKE_FONT=/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf
.venv-zoom/bin/python -u tools/colab_transparent_batch.py
'''.replace('__CUDA_SETUP__', '--cuda cu128' if gpu else '').replace('__DEVICE__', 'cuda' if gpu else 'cpu'))
receipt = root / 'cloud-job.json'
old = json.loads(receipt.read_text()) if receipt.exists() else {}
stat = Path('/proc') / str(old.get('pid', 0)) / 'stat'
if stat.exists() and stat.read_text().split()[2] != 'Z':
    print('KARAOKE_ALREADY_RUNNING', old)
else:
    with (root / 'cloud.log').open('a') as log:
        job = subprocess.Popen(['bash', str(script)], stdout=log, stderr=subprocess.STDOUT)
    receipt.write_text(json.dumps({'pid': job.pid}))
    print('KARAOKE_CLOUD_STARTED', job.pid)
