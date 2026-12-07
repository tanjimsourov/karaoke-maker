"""FTP -> private S3 -> durable GPU jobs -> verified FTP publication.

Uses the existing FTP transport. Re-running is safe: identity includes source
hash, conversion recipe and a durable completion receipt beside the FTP source.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
import time
from urllib.parse import urlparse
import httpx
from cloud.settings import Settings, env_bool
from cloud.storage import Storage, sha256

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from ftp_cloud_batch import Remote, remote_path


def config_from_env():
    config = {
        'host': os.environ['KARAOKE_FTP_HOST'],
        'port': int(os.environ.get('KARAOKE_FTP_PORT', '21')),
        'tls': env_bool('KARAOKE_FTP_TLS', True),
        'user_env': 'KARAOKE_FTP_USER', 'password_env': 'KARAOKE_FTP_PASSWORD',
        'tenant_id': os.environ['CLOUD_FTP_TENANT'],
        'input_folder': remote_path(os.environ['CLOUD_FTP_FOLDER']),
        'extensions': [x.strip().lower() for x in os.environ.get('CLOUD_FTP_EXTENSIONS', '.mp3,.mp4').split(',')],
        'language': os.environ.get('CLOUD_FTP_LANGUAGE', 'auto'),
        'model': os.environ.get('CLOUD_FTP_MODEL', 'htdemucs'),
        'recipe_revision': os.environ.get('CLOUD_RECIPE_REVISION', '1'),
        'workers': int(os.environ.get('CLOUD_FTP_WORKERS', '2')),
        'max_wait_hours': float(os.environ.get('CLOUD_FTP_MAX_WAIT_HOURS', '24')),
    }
    kind = os.environ.get('CLOUD_FTP_SOURCE_TYPE', 'auto')
    if kind not in ('auto', 'mp3', 'mp4', 'zoom', 'singking'):
        raise ValueError('Invalid CLOUD_FTP_SOURCE_TYPE')
    if kind != 'auto': config['source_type'] = kind
    if not 1 <= config['workers'] <= 8 or config['max_wait_hours'] <= 0:
        raise ValueError('FTP workers must be 1..8 and wait hours positive')
    if config['model'] not in ('htdemucs', 'htdemucs_ft'):
        raise ValueError('Invalid CLOUD_FTP_MODEL')
    if not config['extensions'] or set(config['extensions']) - {'.mp3', '.mp4'}:
        raise ValueError('FTP extensions must be .mp3 and/or .mp4')
    for name in ('KARAOKE_FTP_USER', 'KARAOKE_FTP_PASSWORD'):
        if not os.environ.get(name): raise ValueError(f'Set {name}')
    return config


def discover(remote, folder, extensions):
    pending=[folder]
    while pending:
        current=pending.pop()
        for name, facts in remote.list(current):
            if name in ('.','..') or '/' in name or '\\' in name:
                continue
            path=current.rstrip('/')+'/'+name
            if facts.get('type')=='dir':
                if name.casefold() not in ('karaoke','.karaoke-status'):pending.append(path)
            elif Path(name).suffix.lower() in extensions:
                yield path


def conversion_recipe(config, source):
    return {'version': 'gpu-saas-v2', 'tenant_id': config['tenant_id'],
            'language': config.get('language', 'auto'),
            'source_type': config.get('source_type', 'mp3' if PurePosixPath(source).suffix.lower()=='.mp3' else 'mp4'),
            'model': config.get('model', 'htdemucs'), 'delivery': 'both',
            'recipe_revision': config.get('recipe_revision', '1')}


def api_request(client, method, path, **kwargs):
    """Retry transient control-plane failures; job submissions are idempotent."""
    for attempt in range(4):
        try:
            response = getattr(client, method)(path, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt == 3:
                raise
        except httpx.TransportError:
            if attempt == 3:
                raise
        time.sleep(min(20, 2 ** (attempt + 1)))


def convert_one(config, source):
    started=time.time()
    settings=Settings.load();store=Storage(settings);remote=Remote(config)
    identity=hashlib.sha256((source+'gpu-saas-v1').encode()).hexdigest()[:24]
    destination=str(PurePosixPath(source).parent/'karaoke')
    receipt_path=destination+'/.karaoke-status/'+identity+'.json'
    recipe=conversion_recipe(config, source)
    # Verify actual bytes before skipping; a receipt alone is insufficient.
    try:
        receipt=remote.json(receipt_path)
        if receipt['source']==source and receipt.get('recipe')==recipe and remote.digest(source)==receipt['source_sha256'] and remote.digest(receipt['output'])==receipt['sha256']:
            print('[SKIP COMPLETED]',source,flush=True);return
    except (KeyError, ValueError):pass
    except Exception as exc:
        import ftplib
        if not isinstance(exc,ftplib.error_perm) or not str(exc).startswith('550'):raise
    api=os.environ['CLOUD_API_URL'].rstrip('/')
    parsed=urlparse(api)
    if parsed.scheme!='https' and parsed.hostname not in ('127.0.0.1','localhost') and not (api == 'http://api:8000' and env_bool('CLOUD_INTERNAL_API', False)):
        raise ValueError('Use HTTPS for remote control API')
    with tempfile.TemporaryDirectory(dir=settings.scratch,prefix='ftp-') as temp:
        folder=Path(temp);local=folder/('source'+PurePosixPath(source).suffix)
        print('[DOWNLOAD]',source,flush=True)
        remote.download(source,local,int(remote.facts(source)['size']))
        source_hash=sha256(local)
        if remote.digest(source)!=source_hash:
            raise ValueError('FTP source changed or download checksum mismatch')
        source_key=f'sources/{config["tenant_id"]}/{source_hash}{local.suffix}'
        store.upload(local,source_key)
        stem=PurePosixPath(source).stem
        artist,title=stem.split(' - ',1) if ' - ' in stem else ('Unknown',stem)
        body={'tenant_id':config['tenant_id'],'source_key':source_key,'source_sha256':source_hash,
              'title':title,'artist':artist,'language':config.get('language','auto'),
              'source_type':config.get('source_type','mp3' if local.suffix.lower()=='.mp3' else 'mp4'),
              'delivery':'both','model':config.get('model','htdemucs'),
              'recipe_revision':recipe['recipe_revision']}
        with httpx.Client(base_url=api,headers={'X-Admin-Key':settings.admin_secret},timeout=60) as client:
            for attempt in range(12):
                try:
                    health=client.get('/health');health.raise_for_status();break
                except httpx.HTTPError:
                    if attempt == 11: raise
                    time.sleep(5)
            response=api_request(client, 'post', '/v1/jobs', json=body);job_id=response.json()['job_id']
            print('[QUEUED]',source,job_id,flush=True)
            deadline=time.monotonic()+float(config.get('max_wait_hours',24))*3600
            while time.monotonic()<deadline:
                response=api_request(client, 'get', '/v1/admin/jobs/'+job_id);job=response.json()
                print('[STATUS]',job_id,job['status'],job['stage'],flush=True)
                if job['status']=='failed':raise RuntimeError('Job failed after bounded retries: '+job_id)
                if job['status']=='completed':break
                time.sleep(30)
            else:raise TimeoutError('Job remains queued/running; re-run bridge to resume publication')
        asset=job['result']['assets']['video'];output=folder/'karaoke.mp4'
        store.download(asset['key'],output,asset['sha256'])
        target=destination+'/'+stem+' - Karaoke - '+job_id[:8]+'.mp4'
        remote.upload(output,target)
        receipt={'source':source,'source_sha256':source_hash,'output':target,'sha256':sha256(output),
                 'job_id':job_id,'recipe':recipe,'completed':time.time(),'mode':'automatic','end_to_end_seconds':time.time()-started}
        checkpoint=folder/'receipt.json';checkpoint.write_text(json.dumps(receipt))
        remote.upload(checkpoint,receipt_path)
        print('[UPLOADED VERIFIED]',target,flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,help='Optional JSON; otherwise read environment')
    args=parser.parse_args();config=json.loads(args.config.read_text(encoding='utf-8')) if args.config else config_from_env()
    if not config.get('tenant_id'):parser.error('Configure tenant_id')
    settings=Settings.load();Path(settings.scratch).mkdir(parents=True,exist_ok=True)
    sources=list(discover(Remote(config),config['input_folder'],set(config.get('extensions',['.mp3','.mp4']))))
    def run(source):
        try:
            convert_one(config,source)
            return True
        except Exception as exc:
            print('[FAILED]', source, type(exc).__name__, 'Retry by running this batch again.', flush=True)
            return False
    with ThreadPoolExecutor(max_workers=min(8,max(1,int(config.get('workers',2))))) as pool:
        results=list(pool.map(run,sources))
    print('[BATCH FINISHED]',len(results),'checked;',results.count(False),'failed',flush=True)
    if not all(results): raise SystemExit(2)


if __name__=='__main__':main()
