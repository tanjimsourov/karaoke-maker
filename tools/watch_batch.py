"""Live batch monitor: streams batch log + GPU stats, refreshes in place."""
import argparse
import subprocess
import sys
import time

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--interval', type=int, default=5)
args = p.parse_args()

SSH = ['ssh', '-i', r'C:\Users\spicy\.ssh\vast_karaoke', '-p', '50341',
       '-o', 'BatchMode=yes', 'root@144.202.86.188']
EVENTS = ('\\[INPUT\\]|\\[DOWNLOAD|\\[CONVERT\\]|\\[START\\]|\\[DONE\\]|'
          '\\[COMPLETE|\\[FAILED\\]|\\[SKIP|\\[UPLOAD\\]|\\[RESUME|\\[PREFER|\\[GPU\\]|\\[CAPACITY\\]')

def fetch():
    cmd = ("echo '=== GPU ==='; nvidia-smi --query-gpu=utilization.gpu,memory.used "
           "--format=csv,noheader; echo '=== EVENTS ==='; "
           f"grep -E '{EVENTS}' /workspace/batch.log 2>/dev/null | tail -16; "
           "echo '=== LOG TAIL ==='; tail -3 /workspace/batch.log 2>/dev/null")
    out = subprocess.run(SSH + [cmd], capture_output=True, text=True, timeout=30,
                         encoding='utf-8', errors='replace')
    return out.stdout + (out.stderr if out.returncode else '')

sys.stdout.write('\x1b[2J\x1b[H')
while True:
    frame = fetch()
    sys.stdout.write('\x1b[2J\x1b[H')
    sys.stdout.write(f'LIVE KARAOKE BATCH - {time.strftime("%H:%M:%S")}\n')
    sys.stdout.write(frame or '(no response)')
    sys.stdout.write('\n[Ctrl+C to stop]\n')
    sys.stdout.flush()
    time.sleep(max(2, args.interval))
