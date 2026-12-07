import json
import subprocess
from pathlib import Path
root = Path('/content/voxnova-karaoke')
job = json.loads((root / 'cloud-job.json').read_text()) if (root / 'cloud-job.json').exists() else {}
stat = Path('/proc') / str(job.get('pid', 0)) / 'stat'
print('KARAOKE_STATUS', json.dumps({'alive': stat.exists() and stat.read_text().split()[2] != 'Z',
    'result_ready': (root / 'voxnova-transparent-results.zip').exists() and len(list((root / 'out/transparent-audio').glob('*/manifest.json'))) == 2,
    'outputs': [str(p.relative_to(root)) for p in (root / 'out/transparent-audio').rglob('manifest.json')]
               if (root / 'out/transparent-audio').exists() else []}))
print((root / 'cloud.log').read_text()[-1600:] if (root / 'cloud.log').exists() else 'No log yet')
for scan in (root / 'work/local_open_source').glob('*/audio-quality/*/scan.log'):
    print('AUDIO_SCAN', scan.parent.parent.parent.name, scan.read_text()[-160:])
for metrics in (root / 'work/local_open_source').glob('*/stage-metrics.jsonl'):
    rows = [json.loads(line) for line in metrics.read_text().splitlines()[-5:]]
    print('STAGES', metrics.parent.name, [(r['stage'], round(r['wall_seconds'], 1), r['outcome']) for r in rows])
for overlay in (root / 'out/transparent-audio').glob('*/lyrics-transparent.webm'):
    if not (overlay.parent / 'manifest.json').exists():
        try:
            probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', str(overlay)],
                capture_output=True, text=True, timeout=10)
            values = [float(x.split(',')[0]) for x in probe.stdout.splitlines() if x and x.split(',')[0] != 'N/A']
            print('OVERLAY_PROGRESS', overlay.parent.name, 'seconds_encoded', max(values) if values else 0,
                  'bytes', overlay.stat().st_size)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            print('OVERLAY_PROGRESS', overlay.parent.name, 'bytes', overlay.stat().st_size)
