"""Submit the saved FTP karaoke launcher to the user's existing Opera Colab tab."""
import argparse
import base64
from pathlib import Path
import time
import zlib
from playwright.sync_api import sync_playwright


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compute',choices=['auto','cuda','cpu'],default='auto')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    files={name:base64.b64encode((root/'tools'/name).read_bytes()).decode()
           for name in ('colab_one_click.py','cloud_mp3_resume_queue.py','colab_live_progress.py')}
    fixes={name:base64.b64encode((root/'tools'/name).read_bytes()).decode()
           for name in ('local_karaoke.py','transcription_recovery.py','ftp_cloud_batch.py')}
    code="""from pathlib import Path
from google.colab import drive
import os,base64,subprocess,getpass
drive.mount('/content/drive')
base=Path('/content/drive/MyDrive/VoxNova-Karaoke')
assert (base/'project/karaoke.py').is_file(), 'Saved Drive project missing'
for name,payload in FILES.items(): (base/name).write_bytes(base64.b64decode(payload))
for target in (base/'project/tools',Path('/content/karaoke-maker/tools')):
 if target.is_dir():
  for name,payload in FIXES.items():
   p=target/name;temp=p.with_suffix('.update');temp.write_bytes(base64.b64decode(payload));temp.replace(p)
os.environ['KARAOKE_FTP_USER']='ftpAIAPI'
if not os.environ.get('KARAOKE_FTP_PASSWORD'):os.environ['KARAOKE_FTP_PASSWORD']=getpass.getpass('FTP password: ')
with (base/'one-click-launch.log').open('a') as log:
 task=subprocess.Popen(['/usr/bin/python3','-u',str(base/'colab_one_click.py'),'--compute',COMPUTE],env=os.environ.copy(),stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
print('COLAB_START_SUBMITTED',task.pid,flush=True)
""".replace('FILES.items()',repr(files)+'.items()').replace('FIXES.items()',repr(fixes)+'.items()').replace('COMPUTE',repr(args.compute))
    compile(code,'bootstrap','exec')
    with sync_playwright() as p:
        browser=p.chromium.connect_over_cdp('http://127.0.0.1:9224',timeout=15000)
        pages=[t for c in browser.contexts for t in c.pages if 'colab.research.google.com/notebooks/empty.ipynb' in t.url]
        if len(pages)!=1:raise RuntimeError('Keep one Colab tab open in the existing Opera session')
        tab=pages[0]
        text=tab.locator('body').inner_text()
        if '[STATUS]' in text and '[BATCH STOPPED]' not in text and '[NO ACTIVE QUEUE]' not in text:
            print('A live progress viewer is open. Current conversion was left uninterrupted. Stop only the viewer cell before requesting a new launch.')
            return
        tab.keyboard.press('Escape');tab.keyboard.press('Control+m');tab.keyboard.press('b')
        editor=tab.locator('textarea.inputarea').last
        editor.scroll_into_view_if_needed();editor.click(force=True)
        payload=base64.b64encode(zlib.compress(code.encode())).decode()
        tab.keyboard.insert_text("exec(__import__('zlib').decompress(__import__('base64').b64decode("+repr(payload)+"))) # local cloud launcher")
        tab.get_by_role('button',name='Run cell',exact=True).last.click()
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            prompt=tab.locator('input[type=password]')
            if prompt.count():
                from download_first_cloud_output import credentials
                _,secret=credentials('ftpAIApi@185.183.33.18')
                prompt.fill(secret);prompt.press('Enter')
            body=tab.locator('body').inner_text()
            if '\nCOLAB_START_SUBMITTED ' in body:
                print('Cloud launcher submitted. Follow one-click-launch.log / the Colab progress viewer. Conversion itself is not yet verified.')
                return
            if any(s in body for s in ('Are you still there?','Connect to Google Drive','Cannot connect to GPU backend')):
                print('Google requires action in Colab; complete its prompt, then run this command again.')
                return
            time.sleep(2)
        raise RuntimeError('No launch confirmation; inspect the notebook before retrying')


if __name__=='__main__':main()
