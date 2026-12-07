"""Execute this cell in Colab only; no local conversion."""
import json
import shutil
import subprocess
from pathlib import Path

gpu = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total,memory.free',
                      '--format=csv,noheader'], capture_output=True, text=True) if shutil.which('nvidia-smi') else None
print('KARAOKE_PREFLIGHT:' + json.dumps({
    'gpu': gpu.stdout.strip() if gpu else None,
    'disk_free': shutil.disk_usage('/content').free,
    'project_exists': Path('/content/voxnova-karaoke').exists()
}))
