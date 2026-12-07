"""Colab cell: switch our own batch to ASS-only export, retaining model work."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time

assert isinstance(globals().get('_karaoke_patch_files'), dict), 'Use the prepared migration cell with its code payload'
root = Path('/content/voxnova-karaoke')
record = json.loads((root / 'cloud-job.json').read_text())
assert record.get('mode') != 'transparent-only', 'Transparent-only batch already started'
parents, commands = {}, {}
for proc in Path('/proc').iterdir():
    if proc.name.isdigit():
        try:
            parents[int(proc.name)] = int((proc / 'stat').read_text().split()[3])
            commands[int(proc.name)] = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode()
        except OSError:
            pass
roots = [pid for pid, cmd in commands.items() if parents.get(pid) == record['pid']
         and 'tools/colab_transparent_batch.py' in cmd]
if 'tools/colab_transparent_batch.py' in commands.get(record['pid'], ''):
    roots = [record['pid']]
assert len(roots) == 1, ('Expected one karaoke batch', roots)
assert (Path('/proc') / str(roots[0]) / 'cwd').resolve() == root
folder = root / 'work/local_open_source/New_Eyes-873c9534dca6'
ass = root / 'work/bowlnfun' / folder.name / 'karaoke.ass'
assert ass.exists(), 'Existing timed lyric asset missing'
(folder / 'original-ass.sha256').write_text(hashlib.sha256(ass.read_bytes()).hexdigest())
family = set(roots)
for _ in range(12):
    family |= {pid for pid, ppid in parents.items() if ppid in family}
for pid in sorted(family, reverse=True):
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
time.sleep(1)
for lock in (root / 'work/local_open_source').glob('*/running.lock'):
    if int(lock.read_text()) in family:
        lock.unlink()
print('KARAOKE_RENDER_STOPPED_WITH_ASSETS_PRESERVED', sorted(family))
path = root / 'tools/build_bowlnfun_karaoke.py'
source = path.read_text()
if "parser.add_argument('--ass-only'" not in source:
    source = source.replace('args = parser.parse_args()',
        "parser.add_argument('--ass-only',action='store_true')\nargs = parser.parse_args()")
    needle = 'output_ass.write_text(HEADER + "\\n".join(events) + "\\n", encoding="utf-8-sig")'
    assert source.count(needle) == 1
    source = source.replace(needle, needle +
        "\nif args.ass_only:\n    print('ASS ASSET:',output_ass,flush=True)\n    raise SystemExit(0)")
    path.write_text(source)
path = root / 'tools/zoom_local_pipeline.py'
source = path.read_text().replace('def run_renderer(cfg, work, destination, output_name):',
    'def run_renderer(cfg, work, destination, output_name, ass_only=False):')
needle = '    options, render_args = render_options(cfg)'
if "render_args.append('--ass-only')" not in source:
    assert source.count(needle) == 1
    source = source.replace(needle, needle + "\n    if ass_only:render_args.append('--ass-only')")
path.write_text(source)
for name, source in _karaoke_patch_files.items():
    (root / name).write_text(source)
env = {**os.environ, 'KARAOKE_DEVICE': 'cpu',
       'KARAOKE_FONT': '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
       'KARAOKE_LOGO': str(root / 'assets/logo-karaoke-cmyk-transparent.png'),
       'KARAOKE_DEMUCS_PYTHON': str(root / '.venv-demucs/bin/python'),
       'KARAOKE_MODEL_DIR': str(root / 'models'), 'KARAOKE_FFMPEG_THREADS': '2'}
with (root / 'cloud.log').open('a') as log:
    log.write('\n[TRANSPARENT ONLY EXPORT] Reusing validated model work.\n')
    log.flush()
    job = subprocess.Popen([str(root / '.venv-zoom/bin/python'), '-u',
        'tools/colab_transparent_batch.py'], cwd=root, env=env, stdout=log,
        stderr=subprocess.STDOUT, start_new_session=True)
(root / 'cloud-job.json').write_text(json.dumps({'pid': job.pid, 'mode': 'transparent-only'}))
print('TRANSPARENT_BATCH_STARTED', job.pid)
