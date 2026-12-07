"""Windows-friendly REST client: bounded uploads, download each song as it finishes."""
from __future__ import annotations

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import quote, urlsplit
import uuid

import requests

WINDOWS_ROOT = Path(r'C:\Users\spicy\Documents\projects\smc\karaoke-git\pro\inputs\six-video-benchmark')
ROOT = WINDOWS_ROOT if os.name=='nt' else Path(__file__).resolve().parents[1]/'inputs'/'six-video-benchmark'
INPUT_FOLDERS = [ROOT/'folder1',ROOT/'folder2']
# Local-only ledger; never upload or commit it to the GPU server.
COMPLETED_CSV = Path(__file__).resolve().parents[1]/'processed_songs.csv'
API_BASE_URL = os.environ.get('KARAOKE_BATCH_API','https://194.14.47.19').rstrip('/')

def configured_token():
    token=os.environ.get('KARAOKE_BATCH_TOKEN') or os.environ.get('UNIFIED_API_KEY')
    if token:return token
    private=Path(__file__).resolve().parents[1]/'.env.unified.secret'
    if private.is_file():
        for line in private.read_text(encoding='utf-8').splitlines():
            if line.startswith('UNIFIED_API_KEY='):return line.split('=',1)[1]
    return ''

API_TOKEN=configured_token()
RETRYABLE = {429,502,503,504,507}


def sha256(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle,'sha256').hexdigest()


def save_state(path, state):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temp.open('x',encoding='utf-8') as f:
            json.dump(state,f,ensure_ascii=False,indent=2)
            f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def read_state(path):
    if not path.is_file():return None
    return json.loads(path.read_text(encoding='utf-8'))


def wait_delay(deadline, seconds):
    remaining=deadline-time.monotonic()
    if remaining<=0:raise TimeoutError('Job deadline exceeded; rerun to resume')
    time.sleep(min(seconds,remaining))


def request_retry(call, deadline):
    delay=1
    while time.monotonic()<deadline:
        try:
            response=call()
            if response.status_code not in RETRYABLE:return response
            response.close()
        except (requests.ConnectionError,requests.Timeout):
            pass
        wait_delay(deadline,delay);delay=min(15,delay*2)
    raise TimeoutError('Network/queue deadline exceeded; rerun to resume')


def download_file(session, url, target, expected, size, deadline):
    """Publish only after full size/hash verification; never overwrite another output."""
    if not re.fullmatch(r'[0-9a-f]{64}',expected or '') or not isinstance(size,int) or size<1:
        raise ValueError('Server did not provide a valid output checksum and size')
    part=target.with_name(target.name+'.'+uuid.uuid4().hex+'.part')
    digest,count=hashlib.sha256(),0
    try:
        with request_retry(lambda:session.get(url,stream=True,timeout=(30,300)),deadline) as response:
            response.raise_for_status()
            with part.open('xb') as out:
                for chunk in response.iter_content(chunk_size=1024*1024):
                    if time.monotonic()>=deadline:raise TimeoutError('Download deadline exceeded; rerun to resume')
                    if not chunk:continue
                    count+=len(chunk)
                    if count>size:raise ValueError('Downloaded file exceeds expected size')
                    digest.update(chunk);out.write(chunk)
                out.flush();os.fsync(out.fileno())
        if count!=size or digest.hexdigest()!=expected:
            raise ValueError('Downloaded file size/checksum mismatch')
        if os.name=='nt':
            # Windows rename rejects an existing target. Both paths are on the same disk.
            os.rename(part,target)
        else:
            # POSIX rename overwrites; hard-link publication is atomic and exclusive.
            os.link(part,target)
    finally:
        part.unlink(missing_ok=True)


def acknowledge_saved(session, api, statefile, state, deadline):
    """Only called after a durable, checksum-verified local publish."""
    if state.get('cleanup_complete') is True:
        return
    if not state.get('job_id'):
        raise ValueError('Missing server job ID; cannot confirm cleanup')
    url=api+'/v1/jobs/'+state['job_id']+'/ack'
    receipt={'output_sha256':state['output_sha256'],'output_size':state['output_size']}
    response=request_retry(lambda:session.post(url,json=receipt,timeout=(30,300)),deadline)
    response.raise_for_status()
    result=response.json()
    if result.get('status')!='delivered' or result.get('cleanup_complete') is not True:
        raise RuntimeError('Local output saved, but GPU workspace cleanup not confirmed; rerun to retry')
    state['cleanup_complete']=True
    save_state(statefile,state)
    print(f'[GPU CLEANED] {state["job_id"]}',flush=True)


def run_file(source, outdir, settings):
    source=Path(source);outdir=Path(outdir)
    outdir.mkdir(parents=True,exist_ok=True)
    target=outdir/(source.stem+'_Karaoke.mp4')
    source_hash=sha256(source)
    identity={'source':str(source.resolve()),'input_sha256':source_hash,
              'api':settings['api'],'source_type':settings['source_type'],'language':settings['language']}
    keyname=hashlib.sha256(source.name.casefold().encode()).hexdigest()
    statefile=outdir/'.karaoke-state'/(keyname+'.json')
    state=read_state(statefile)
    if target.exists():
        if (state and state.get('identity')==identity and state.get('output_sha256')
                and sha256(target)==state['output_sha256']):
            # Also resume a lost acknowledgement, including local saves by v2.0.
            state['status']='saved';state['output_size']=target.stat().st_size;save_state(statefile,state)
            if state.get('cleanup_complete') is not True:
                with requests.Session() as session:
                    session.headers['Authorization']='Bearer '+settings['token']
                    if settings.get('ca_bundle'):session.verify=str(settings['ca_bundle'])
                    acknowledge_saved(session,settings['api'],statefile,state,time.monotonic()+settings['timeout_seconds'])
            print(f'[SKIP] Verified local output and cleanup receipt: {target}',flush=True);return True
        raise FileExistsError(f'Refusing to overwrite existing unverified output: {target}')
    if not state or state.get('identity')!=identity:
        state={'identity':identity,'attempt':0,'status':'new','review_required':True}
    elif state.get('status') in {'failed','needs_review'}:
        if not settings.get('retry_failed'):
            print(f'[REVIEW/FAILED] {source.name}: {state.get("error")}; use --retry-failed after resolving',flush=True)
            return False
        state={'identity':identity,'attempt':int(state.get('attempt',0))+1,'status':'new','review_required':True}
    idempotency=hashlib.sha256(json.dumps({'identity':identity,'attempt':state['attempt']},sort_keys=True).encode()).hexdigest()
    state['request_key']=idempotency
    save_state(statefile,state)
    deadline=time.monotonic()+settings['timeout_seconds']
    api=settings['api']
    with requests.Session() as session:
        session.headers['Authorization']='Bearer '+settings['token']
        if settings.get('ca_bundle'):session.verify=str(settings['ca_bundle'])
        def submit():
            with source.open('rb') as handle:
                return session.post(api+'/v1/jobs/upload',data=handle,headers={
                    'Content-Type':'application/octet-stream','X-Filename':quote(source.name,safe=''),
                    'X-Input-SHA256':source_hash,'Idempotency-Key':idempotency,
                    'X-Source-Type':settings['source_type'],'X-Language':settings['language']},
                    timeout=(30,3600))
        last=None
        while time.monotonic()<deadline:
            if not state.get('job_id'):
                response=request_retry(submit,deadline);response.raise_for_status()
                state['job_id']=response.json()['job_id'];state['status']='submitted'
                save_state(statefile,state)
            job_url=api+'/v1/jobs/'+state['job_id']
            response=request_retry(lambda:session.get(job_url,timeout=30),deadline)
            if response.status_code==404:
                # A lost/expired server record or aborted upload can be resubmitted safely.
                state.pop('job_id',None);save_state(statefile,state);wait_delay(deadline,1);continue
            response.raise_for_status();job=response.json();status=job['status']
            if job.get('input_sha256') and job['input_sha256']!=source_hash:
                raise ValueError('Server job belongs to a different source checksum')
            if status in {'failed','needs_review'}:
                state.update(status=status,error=job.get('error'));save_state(statefile,state)
                print(f'[{status.upper()}] {source}: {job.get("error")}',flush=True);return False
            if status in {'delivered','cleanup_pending'}:
                # The previous verified local output was removed after receipt.
                # Create a new attempt, not a duplicate idempotent request.
                state={'identity':identity,'attempt':int(state.get('attempt',0))+1,
                       'status':'new','review_required':True}
                idempotency=hashlib.sha256(json.dumps({'identity':identity,'attempt':state['attempt']},sort_keys=True).encode()).hexdigest()
                state['request_key']=idempotency;save_state(statefile,state)
                continue
            if status=='completed':
                if not isinstance(job.get('review_required'), bool):
                    raise ValueError('Missing review status from server')
                state.update(status='downloading',output_sha256=job['output_sha256'],
                             output_size=job['output_size'],review_required=job['review_required'])
                # Persist hash BEFORE publishing so a crash after local save is recoverable.
                save_state(statefile,state)
                if job.get('evidence_url'):
                    ev=request_retry(lambda:session.get(job_url+'/evidence',timeout=30),deadline)
                    if ev.status_code==200:
                        state['evidence']=ev.json();save_state(statefile,state)
                    elif ev.status_code!=404:ev.raise_for_status()
                download_file(session,job_url+'/output',target,state['output_sha256'],state['output_size'],deadline)
                state['status']='saved';save_state(statefile,state)
                print(f'[SAVED] {target} (automatic export; no human approval claimed)',flush=True)
                acknowledge_saved(session,api,statefile,state,deadline)
                return True
            if status not in {'uploading','queued','processing'}:
                raise RuntimeError(f'Unexpected server status: {status!r}')
            if status!=last:
                print(f'[{status.upper()}] {source.name}',flush=True);last=status
            wait_delay(deadline,settings['poll_seconds'])
    raise TimeoutError(f'Job deadline exceeded: {source}; rerun to resume')


def record_completed(path, song=None):
    """Atomically maintain a local two-column CSV. Called only by the batch
    coordinator (one client process per ledger). A crash after a successful
    delivery is repaired on rerun by the existing verified-output skip path.
    """
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    fields=['song','status']
    rows=[]
    if path.exists():
        with path.open('r',newline='',encoding='utf-8') as handle:
            reader=csv.DictReader(handle)
            if reader.fieldnames!=fields:
                raise ValueError(f'Unexpected completion CSV columns: {path}')
            rows=list(reader)
        if any(set(row)!=set(fields) or not row.get('song') or row.get('status')!='Completed' for row in rows):
            raise ValueError(f'Invalid completion CSV row: {path}')
        if song is None or any(os.path.normcase(row['song'])==os.path.normcase(song) for row in rows):
            return
    if song is not None:
        rows.append({'song':song,'status':'Completed'})
    temp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w',newline='',encoding='utf-8') as handle:
            writer=csv.DictWriter(handle,fieldnames=fields)
            writer.writeheader();writer.writerows(rows)
            handle.flush();os.fsync(handle.fileno())
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def completion_name(source, base):
    """Record folder/name.ext relative to the shared input parent."""
    path=Path(source).resolve()
    try:
        return path.relative_to(base).as_posix() if base is not None else path.as_posix()
    except ValueError:
        return path.as_posix()


def process_folders(folders,settings):
    """Discover all direct children first; one bounded task pool across both folders."""
    jobs=[];failed=False
    suffix='.mp3' if settings['source_type']=='mp3' else '.mp4'
    seen_folders=set()
    for folder in map(Path,folders):
        resolved=folder.resolve()
        if resolved in seen_folders:continue
        seen_folders.add(resolved)
        if not folder.is_dir():
            print(f'Missing input folder: {folder}',file=sys.stderr);failed=True;continue
        sources=sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower()==suffix),
                       key=lambda p:(p.name.casefold(),p.name))
        names=set()
        for source in sources:
            name=(source.stem+'_Karaoke.mp4').casefold()
            if name in names:
                print(f'Case-insensitive output collision: {source}',file=sys.stderr);failed=True
            names.add(name)
            jobs.append((source,folder/'karaoke'))
    if failed:return 1
    ledger=Path(settings.get('completed_csv') or COMPLETED_CSV)
    # The default folders share the configured input root. Custom folders
    # use a shared parent; separate Windows drives use absolute names.
    try:
        base=Path(os.path.commonpath([str(folder.parent) for folder in seen_folders])) if seen_folders else None
    except ValueError:
        base=None
    record_completed(ledger)
    if not jobs:
        print(f'No {suffix} files found in configured folders.');return 0
    print(f'[BATCH] {len(jobs)} songs; at most {settings["parallel"]} in flight',flush=True)
    benchmark=settings.get('benchmark_report')
    started=time.monotonic()
    prior={}
    rows=[]
    if benchmark:
        for source,out in jobs:
            key=hashlib.sha256(source.name.casefold().encode()).hexdigest()
            prior[source]={'existing_output':(out/(source.stem+'_Karaoke.mp4')).exists(),
                           'existing_state':(out/'.karaoke-state'/(key+'.json')).exists()}
    with ThreadPoolExecutor(max_workers=settings['parallel']) as pool:
        futures={pool.submit(run_file,source,out,settings):source for source,out in jobs}
        for future in as_completed(futures):
            source=futures[future]
            ok=False
            try:
                if future.result():
                    # Success means the local output was verified AND the
                    # server acknowledged its cleanup. No failed song is logged.
                    record_completed(ledger,completion_name(source,base))
                    ok=True
                else:failed=True
            except Exception as exc:
                print(f'[FAILED] {source}: {exc}',file=sys.stderr,flush=True);failed=True
            if benchmark:
                rows.append({'song':completion_name(source,base),'delivered':ok,
                             'batch_elapsed_seconds':round(time.monotonic()-started,3),**prior[source]})
    elapsed=time.monotonic()-started
    if benchmark:
        delivered=sum(row['delivered'] for row in rows)
        fresh=sum(row['delivered'] and not (row['existing_output'] or row['existing_state']) for row in rows)
        all_fresh=(len(rows)==32 and fresh==32)
        report={'input_songs':len(jobs),'verified_deliveries':delivered,
                'deliveries_without_prior_local_state':fresh,'wall_seconds':round(elapsed,3),
                'fresh_delivery_rate_per_hour':round(fresh*3600/max(elapsed,.001),2),
                'target_seconds':2700,'target_32_fresh_deliveries_met':all_fresh and elapsed<=2700,
                'note':'Client wall time includes upload, queue, conversion, download and acknowledgement. No prior local state does not prove uncached server inference.',
                'songs':rows}
        save_state(Path(benchmark),report)
        print(f'[BENCHMARK] {delivered}/{len(jobs)} verified deliveries in {elapsed:.1f}s; report: {benchmark}',flush=True)
    return int(failed)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--folder',action='append',type=Path,help='Local source folder; repeat to process multiple folders')
    p.add_argument('--api',default=API_BASE_URL)
    p.add_argument('--ca-bundle',type=Path,help='Private TLS CA certificate copied securely from server')
    p.add_argument('--parallel',type=int,default=32)
    p.add_argument('--completed-csv',type=Path,default=COMPLETED_CSV,help='Local completion ledger (never uploaded)')
    p.add_argument('--source-type',choices=['mp4','mp3','zoom','singking'],default='mp4')
    p.add_argument('--language',default=os.environ.get('KARAOKE_LANGUAGE','auto'))
    p.add_argument('--poll-seconds',type=float,default=3)
    p.add_argument('--timeout-seconds',type=int,default=86400)
    p.add_argument('--retry-failed',action='store_true')
    p.add_argument('--benchmark-report',type=Path,help='Write local wall-time and verified delivery metrics (no credentials)')
    p.add_argument('--allow-http',action='store_true',help='Explicitly allow insecure non-loopback HTTP; use only trusted networks')
    a=p.parse_args(argv)
    if not API_TOKEN:p.error('Set KARAOKE_BATCH_TOKEN or copy the private .env.unified.secret into the project root')
    if a.ca_bundle and not a.ca_bundle.is_file():p.error('TLS CA bundle not found')
    api=a.api.rstrip('/');parts=urlsplit(api)
    if parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        p.error('Invalid API URL')
    if parts.scheme=='http' and parts.hostname not in {'localhost','127.0.0.1','::1'} and not a.allow_http:
        p.error('Use HTTPS or an SSH tunnel for non-local endpoints (or explicitly --allow-http)')
    if not 1<=a.parallel<=32 or a.poll_seconds<=0 or a.timeout_seconds<=0:p.error('Invalid concurrency or timeout')
    if not re.fullmatch(r'auto|[a-z]{2,3}',a.language) or (a.source_type in {'zoom','singking'} and a.language=='auto'):
        p.error('Screen recordings require a fixed language')
    return process_folders(a.folder or INPUT_FOLDERS,{**vars(a),'api':api,'token':API_TOKEN})


if __name__=='__main__':raise SystemExit(main())
