import ftplib, ssl, os, sys
sys.path.insert(0, '/workspace/pro/tools')
from ftp_cloud_batch import Remote
import json
config = json.loads(open('/workspace/pro/config/ftp-gpu.h100.json').read())
remote = Remote(config)
try:
    with remote.connection() as ftp:
        print('FTP connection OK')
        rows = remote.list('/Basic & More Danish/MP4')
        print(f'Found {len(rows)} items in input folder')
        for name, facts in rows[:5]:
            print(f'  {name}: {facts.get("type")}')
except Exception as e:
    print(f'FTP ERROR: {type(e).__name__}: {e}')
