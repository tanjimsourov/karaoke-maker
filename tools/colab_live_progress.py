"""Read-only terminal-style progress for a running Colab FTP batch."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import time
from zoneinfo import ZoneInfo


def queue_pids(proc=Path('/proc')):
    found=[]
    for path in proc.glob('[0-9]*/cmdline'):
        try:
            args=path.read_bytes().split(b'\0')
            if any(x.endswith(b'/cloud_mp3_resume_queue.py') for x in args):
                found.append(int(path.parent.name))
        except OSError:
            pass
    return found


def summary(base):
    path=base/'mp3-resume-record.json'
    try:
        songs=json.loads(path.read_text(encoding='utf8'))['songs']
        counts=Counter(x.get('status','unknown') for x in songs.values())
        return dict(counts)
    except (OSError,ValueError,KeyError):
        return {'resume_record':'unavailable'}


def watch(base, interval=10, log_name='resume-gpu.log'):
    log=base/log_name
    position=0
    seen=False
    missing=0
    print('VOXNOVA LIVE CONVERSION — read-only progress',flush=True)
    print('Log:',log,flush=True)
    print('Counts come from Drive receipts; running markers can survive interruptions.',flush=True)
    while True:
        pids=queue_pids()
        seen=seen or bool(pids)
        if log.exists():
            size=log.stat().st_size
            if position>size:position=0
            with log.open('r',encoding='utf8',errors='replace') as source:
                if position==0:
                    source.seek(max(0,size-6000))
                else:
                    source.seek(position)
                chunk=source.read()
                position=source.tell()
            if chunk:
                print(chunk.replace('\r','\n'),end='',flush=True)
            age=round(time.time()-log.stat().st_mtime)
        else:
            age='no log yet'
        now=datetime.now(ZoneInfo('Asia/Dhaka')).strftime('%Y-%m-%d %I:%M:%S %p')
        print('\n[STATUS]',now,'Dhaka | queue PIDs:',pids,
              '| last log update seconds ago:',age,'| receipts:',summary(base),flush=True)
        if not pids:
            missing+=1
            if seen and missing>=2:
                counts=summary(base)
                print('\n[BATCH STOPPED] Final recorded counts:',counts,flush=True)
                print('Completed = recorded uploads. Failed/pending songs are not completed.',flush=True)
                return counts
            if not seen and missing>=3:
                print('[NO ACTIVE QUEUE] Conversion is not currently running. Records:',summary(base),flush=True)
                return summary(base)
        else:
            missing=0
        time.sleep(interval)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--drive-root',type=Path,default=Path('/content/drive/MyDrive/VoxNova-Karaoke'))
    parser.add_argument('--interval',type=int,default=10)
    args=parser.parse_args()
    if args.interval<2:parser.error('interval must be at least 2 seconds')
    watch(args.drive_root,args.interval)
