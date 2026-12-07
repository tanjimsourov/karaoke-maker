from pathlib import Path
import subprocess,json
print('KARAOKE_RESUME_PREFLIGHT')
print('GPU',subprocess.getoutput('nvidia-smi --query-gpu=name,memory.total --format=csv,noheader'))
b=Path('/content/drive/MyDrive/VoxNova-Karaoke')
print('DRIVE',b.exists(),'PROJECT',(Path('/content/karaoke-maker')/'karaoke.py').exists())
print('CHECKPOINT',(b/'mp3-resume-record.json').exists())
if (b/'mp3-resume-record.json').exists():
 from collections import Counter
 print('SAVED_COUNTS',dict(Counter(v.get('status') for v in json.loads((b/'mp3-resume-record.json').read_text())['songs'].values())))
print('PREFLIGHT_END')
