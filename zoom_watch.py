"""Run only the Zoom screen-import batch whenever new MP4s arrive."""
import os
import signal
import subprocess
import sys
import time


stopping = False
child = None


def stop(_number, _frame):
    global stopping
    stopping = True
    if child is not None and child.poll() is None:
        child.terminate()


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)

if os.environ.get('KARAOKE_SOURCE_TYPE') != 'zoom':
    raise SystemExit('This container accepts only KARAOKE_SOURCE_TYPE=zoom')

interval = int(os.environ.get('KARAOKE_ZOOM_POLL_SECONDS', '60'))
if interval < 10:
    raise SystemExit('KARAOKE_ZOOM_POLL_SECONDS must be at least 10')

while not stopping:
    child = subprocess.Popen([sys.executable, '-u', '/app/tools/server_batch.py'])
    child.wait()
    child = None
    if stopping:
        break
    print(f'[ZOOM WATCH] Checking for new songs in {interval}s', flush=True)
    end = time.monotonic() + interval
    while not stopping and time.monotonic() < end:
        time.sleep(min(1, max(0, end - time.monotonic())))
