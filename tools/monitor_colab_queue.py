"""Observe the existing Colab session every 15 minutes; never bypass runtime limits."""
import argparse
import json
import time
from pathlib import Path
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
REMOTE = '''import os,json,subprocess,time
from pathlib import Path
from collections import Counter
b=Path('/content/drive/MyDrive/VoxNova-Karaoke')
active=[]
for f in Path('/proc').glob('[0-9]*/cmdline'):
 try:
  args=f.read_bytes().split(bytes([0]))
  if any(x.endswith(b'/cloud_mp3_resume_queue.py') for x in args): active.append(int(f.parent.name))
 except OSError: pass
gpu=subprocess.run(['sh','-c','nvidia-smi --query-gpu=name,utilization.gpu,memory.used --format=csv,noheader'],capture_output=True,text=True)
record=b/'mp3-resume-record.json'
state=json.loads(record.read_text()) if record.exists() else {'songs':{}}
counts=dict(Counter(x.get('status','unknown') for x in state['songs'].values()))
log=b/'resume-gpu.log'
result={'run_id':RUN_ID,'time':time.time(),'gpu':gpu.stdout.strip(),'drive':b.exists(),'workers_processes':active,'counts':counts,'action':'observe'}
ready=(Path('/content/karaoke-maker/.venv-zoom/bin/python').exists() and (b/'cloud_mp3_resume_queue.py').exists())
if PUSH and not active and gpu.returncode==0 and ready and os.environ.get('KARAOKE_FTP_PASSWORD'):
 with log.open('a') as output:
  child=subprocess.Popen(['/content/karaoke-maker/.venv-zoom/bin/python','-u',str(b/'cloud_mp3_resume_queue.py')],env=os.environ.copy(),stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
 result.update(action='resumed',pid=child.pid)
elif not active: result['action']='blocked_missing_runtime_or_credentials'
if log.exists():
 result['log_age_seconds']=round(time.time()-log.stat().st_mtime)
 result['recent_events']=[x for x in log.read_text().splitlines() if any(k in x for k in ('[DONE]','[FAILED]','[COMPLETE','[WORKERS]','[QUEUE PROGRESS]'))][-12:]
print('COLAB_MONITOR_RESULT '+json.dumps(result))
'''


def check(endpoint, push):
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint)
        pages = [t for c in browser.contexts for t in c.pages if 'colab.research.google.com/notebooks/empty.ipynb' in t.url]
        if len(pages) != 1:
            raise RuntimeError('Expected one existing Colab tab; no browser launched')
        page = pages[0]
        body = page.locator('body').inner_text()
        if any(s in body for s in ('Runtime disconnected','Are you still there?','Cannot connect to GPU backend','Connect to Google Drive')):
            return {'action':'blocked_user_action_required','time':time.time()}
        page.keyboard.press('Escape')
        page.keyboard.press('Control+m')
        page.keyboard.press('b')
        editor = page.locator('textarea.inputarea').last
        editor.scroll_into_view_if_needed()
        editor.click(force=True)
        run_id=str(time.time_ns())
        code = 'RUN_ID='+repr(run_id)+'\nPUSH='+repr(push)+'\n'+REMOTE
        page.keyboard.insert_text('exec('+repr(code)+') # local queue monitor')
        page.get_by_role('button', name='Run cell', exact=True).last.click()
        deadline = time.monotonic()+60
        while time.monotonic()<deadline:
            for frame in page.frames:
                try:
                    text = frame.locator('body').inner_text(timeout=600)
                except Exception:
                    continue
                for line in reversed(text.splitlines()):
                    if line.startswith('COLAB_MONITOR_RESULT {'):
                        result=json.loads(line.removeprefix('COLAB_MONITOR_RESULT '))
                        if result.get('run_id')==run_id:return result
            time.sleep(2)
        raise RuntimeError('No fresh Colab result; queue state not confirmed')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--endpoint',default='http://127.0.0.1:9224')
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    folder=ROOT/'reports/colab-monitor';folder.mkdir(parents=True,exist_ok=True)
    import msvcrt
    with (folder/'monitor.lock').open('a+') as lock:
        lock.seek(0);lock.write('0');lock.flush();lock.seek(0)
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        while True:
            try: result=check(args.endpoint,args.resume)
            except Exception as exc: result={'action':'monitor_error','error':str(exc),'time':time.time()}
            result['checked_utc']=datetime.now(timezone.utc).isoformat()
            (folder/'latest.json').write_text(json.dumps(result,indent=2),encoding='utf8')
            with (folder/'history.jsonl').open('a',encoding='utf8') as out:out.write(json.dumps(result)+'\n')
            print(json.dumps(result),flush=True)
            if args.once:return
            time.sleep(900)


if __name__=='__main__':main()
