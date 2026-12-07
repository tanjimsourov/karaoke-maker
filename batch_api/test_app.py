"""REST contract tests; the expensive GPU converter is replaced at its boundary."""
import hashlib
import json
import importlib.util
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

SPEC = importlib.util.spec_from_file_location('karaoke_batch_test_api', Path(__file__).with_name('app.py'))
os.environ['BATCH_API_TOKEN'] = 'test-token'
os.environ['BATCH_GPU_DEVICES'] = '0,1'
os.environ['BATCH_WORKERS_PER_GPU'] = '10'
os.environ['BATCH_MIN_FREE_BYTES'] = '0'
api = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(api)
AUTH = {'Authorization': 'Bearer test-token'}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def upload(client, filename='Artist - S\u00e5ng.mp4', data=b'video', key=None, **extra):
    headers = {**AUTH, 'X-Filename': quote(filename), 'X-Input-SHA256': sha(data),
               'Idempotency-Key': key or sha(filename.encode() + data), **extra}
    return client.post('/v1/jobs/upload', headers=headers, content=data)


def wait_for(client, job_id, expected='completed', timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        response = client.get(f'/v1/jobs/{job_id}', headers=AUTH)
        response.raise_for_status()
        status = response.json()
        if status['status'] == expected:
            return status
        if status['status'] in {'completed', 'failed', 'needs_review'}:
            raise AssertionError(status)
        time.sleep(.02)
    raise AssertionError(f'Job {job_id} did not reach {expected}')


@pytest.fixture
def isolated(tmp_path):
    with patch.multiple(api, ROOT=tmp_path, DB=tmp_path/'jobs.sqlite3', MAX_FILES=20,
                        MAX_UPLOAD=1024*1024, MIN_FREE=0, GPU_DEVICES=['0','1'],
                        WORKERS_PER_GPU=10):
        api.init_db()
        yield tmp_path


def test_authentication_traversal_and_invalid_digest(isolated):
    with TestClient(api.app) as client:
        assert client.post('/v1/jobs/upload', content=b'x').status_code == 401
        assert upload(client, '../bad.mp4').status_code == 400
        assert upload(client, 'bad.exe').status_code == 400
        assert upload(client, 'bad.mp4', **{'X-Input-SHA256': '0'*64}).status_code == 422
        assert not list(isolated.glob('*/input'))


def test_twenty_conversion_workers_on_two_devices_and_early_delivery(isolated):
    lock, all_started, release, first = threading.Lock(), threading.Event(), threading.Event(), threading.Event()
    seen = []
    def converter(source, work, config):
        with lock:
            seen.append((source.name, config['gpu']))
            if len(seen) == 20:
                all_started.set()
        if source.name == 'song0.mp4':
            assert all_started.wait(5)
            first.set()
        else:
            assert release.wait(8)
        work.mkdir(parents=True, exist_ok=True)
        result = work/'converted.mp4'
        result.write_bytes(b'converted:' + source.read_bytes())
        return result
    with patch.object(api, 'convert', converter), patch.object(api, 'validate_mp4', lambda path: None):
        with TestClient(api.app) as client:
            try:
                with ThreadPoolExecutor(max_workers=20) as pool:
                    responses = list(pool.map(lambda n: upload(client, f'song{n}.mp4', str(n).encode()), range(20)))
                assert all(r.status_code == 202 for r in responses), [r.text for r in responses]
                assert all_started.wait(5)
                assert len(seen) == 20
                assert sum(gpu == '0' for _, gpu in seen) == 10
                assert sum(gpu == '1' for _, gpu in seen) == 10
                assert first.wait(5)
                job0 = responses[0].json()['job_id']
                state = wait_for(client, job0)
                assert state['review_required'] is False
                assert state['approval'] == 'automatic_unreviewed'
                assert state['output_sha256'] == sha(b'converted:0')
                assert client.get(f'/v1/jobs/{job0}/output', headers=AUTH).content == b'converted:0'
                # Other jobs are still running when the first file is downloadable.
                assert client.get(f"/v1/jobs/{responses[1].json()['job_id']}", headers=AUTH).json()['status'] == 'processing'
                extra = upload(client, 'extra.mp4', b'extra')
                assert extra.status_code == 202  # one slot opened
                assert upload(client, 'overflow.mp4', b'overflow').status_code == 429
            finally:
                release.set()
            for response in responses[1:]:
                wait_for(client, response.json()['job_id'])


def test_idempotency_unicode_and_queue_atomicity(isolated):
    release = threading.Event()
    def converter(source, work, config):
        release.wait(5)
        work.mkdir(parents=True, exist_ok=True)
        result = work/'rendered.mp4'; result.write_bytes(source.read_bytes()); return result
    with patch.object(api,'convert',converter), patch.object(api,'validate_mp4',lambda path: None), patch.object(api,'MAX_FILES',1):
        with TestClient(api.app) as client:
            try:
                result = upload(client)
                assert result.status_code == 202
                again = upload(client)
                assert again.status_code == 202 and again.json()['job_id'] == result.json()['job_id']
                assert upload(client, 'other.mp4').status_code == 429
                assert upload(client, data=b'different', key=sha('Artist - S\u00e5ng.mp4'.encode()+b'video')).status_code == 409
            finally:
                release.set()
            state = wait_for(client,result.json()['job_id'])
            assert state['filename'] == 'Artist - S\u00e5ng.mp4'
            assert state['output_sha256'] == sha(b'video')


def test_interrupted_upload_and_processing_recovery(isolated):
    now = time.time()
    for job_id, status, exists in [('00000000-0000-0000-0000-000000000001','processing',True),
                                   ('00000000-0000-0000-0000-000000000002','processing',False),
                                   ('00000000-0000-0000-0000-000000000003','uploading',True)]:
        if exists:
            path = isolated/job_id/'input'/'song.mp4'; path.parent.mkdir(parents=True); path.write_bytes(b'x')
        with api.db() as connection:
            connection.execute('INSERT INTO jobs(id,status,filename,size,created,updated,input_sha256) VALUES(?,?,?,?,?,?,?)',
                               (job_id,status,'song.mp4',1,now,now,sha(b'x')))
    api.clean_old()
    with api.db() as connection:
        rows = dict(connection.execute('SELECT id,status FROM jobs'))
    assert rows == {'00000000-0000-0000-0000-000000000001':'queued','00000000-0000-0000-0000-000000000002':'failed'}
    assert not (isolated/'00000000-0000-0000-0000-000000000003').exists()


def test_invalid_video_not_published(isolated):
    def converter(source, work, config):
        work.mkdir(parents=True, exist_ok=True)
        result=work/'broken.mp4';result.write_bytes(b'not an MP4');return result
    with patch.object(api,'convert',converter):
        with TestClient(api.app) as client:
            r=upload(client,'song.mp4'); assert r.status_code==202
            state=wait_for(client,r.json()['job_id'],'failed')
            assert state['download_url'] is None
            assert client.get(f"/v1/jobs/{r.json()['job_id']}/output",headers=AUTH).status_code==409
            assert (isolated/r.json()['job_id']/'input'/'song.mp4').exists()


def test_legacy_job_checksum_recovery(isolated):
    job_id = '00000000-0000-0000-0000-000000000004'
    source = isolated/job_id/'input'/'song.mp4'
    source.parent.mkdir(parents=True); source.write_bytes(b'x')
    with api.db() as conn:
        conn.execute('INSERT INTO jobs(id,status,filename,size,created,updated) VALUES(?,?,?,?,?,?)',
                     (job_id,'processing','song.mp4',1,time.time(),time.time()))
    api.clean_old()
    with api.db() as conn:
        row = conn.execute('SELECT status,input_sha256 FROM jobs WHERE id=?',(job_id,)).fetchone()
    assert tuple(row) == ('queued',sha(b'x'))


def test_invalid_filename_encoding_is_rejected(isolated):
    with TestClient(api.app) as client:
        assert upload(client, **{'X-Filename':'%FF.mp4'}).status_code == 400


def test_real_http_client_downloads_two_valid_videos(isolated):
    """Real HTTP + FFmpeg decode + folder routing. GPU processing is substituted by a copy."""
    import shutil
    import socket
    import subprocess
    import sys
    import uvicorn
    from batch_api import client as local
    if not shutil.which('ffmpeg'):
        pytest.skip('FFmpeg unavailable')
    video=isolated/'fixture.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=black:s=160x96:r=10',
                    '-f','lavfi','-i','sine=frequency=440','-t','1','-c:v','libx264','-threads','1',
                    '-c:a','aac',str(video)],check=True,timeout=30)
    folders=[isolated/'folder1',isolated/'folder2']
    for folder in folders:
        folder.mkdir(); shutil.copyfile(video,folder/'same-song.mp4')
    def converter(source,work,config):
        work.mkdir(parents=True,exist_ok=True)
        result=work/'rendered.mp4';shutil.copyfile(source,result);return result
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(api.app,log_level='error',lifespan='on'))
    with patch.object(api,'convert',converter),patch.object(api,'WORKERS_PER_GPU',1):
        thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True);thread.start()
        try:
            end=time.monotonic()+10
            while not server.started and time.monotonic()<end:time.sleep(.05)
            assert server.started
            settings={'api':f'http://127.0.0.1:{port}','token':'test-token','source_type':'mp4',
                      'language':'auto','parallel':20,'poll_seconds':.05,'timeout_seconds':20,'retry_failed':False}
            assert local.process_folders(folders,settings)==0
            for folder in folders:
                result=folder/'karaoke'/'same-song_Karaoke.mp4'
                assert result.read_bytes()==video.read_bytes()
                api.validate_mp4(result)
            # A second invocation must verify and skip existing files without a new job.
            assert local.process_folders(folders,settings)==0
            with api.db() as connection:
                receipts=connection.execute('SELECT id,status FROM jobs').fetchall()
                assert len(receipts)==2 and all(r['status']=='delivered' for r in receipts)
            assert all(not (isolated/r['id']).exists() for r in receipts)
            for folder in folders:
                saved=json.loads(next((folder/'karaoke'/'.karaoke-state').glob('*.json')).read_text())
                assert saved['cleanup_complete'] is True
        finally:
            server.should_exit=True;thread.join(10);sock.close()


def test_ack_cleans_only_received_workspace_and_is_idempotent(isolated):
    def converter(source, work, config):
        work.mkdir(parents=True, exist_ok=True)
        (work/'lyrics.json').write_text('{}')
        (work/'content-reports').mkdir()
        (work/'content-reports'/'report.json').write_text('{}')
        result=work/'rendered.mp4'; result.write_bytes(b'output'); return result
    shared=isolated/'shared-model'; shared.mkdir(); (shared/'weights').write_bytes(b'keep')
    with patch.object(api,'convert',converter),patch.object(api,'validate_mp4',lambda p:None):
        with TestClient(api.app) as client:
            job_id=upload(client,'song.mp4').json()['job_id']
            state=wait_for(client,job_id)
            path=f'/v1/jobs/{job_id}'
            receipt={'output_sha256':sha(b'output'),'output_size':6}
            assert client.post(path+'/ack',json=receipt).status_code==401
            assert client.post(path+'/ack',headers=AUTH,json={**receipt,'output_size':5}).status_code==409
            assert client.post(path+'/ack',headers=AUTH,json={**receipt,'output_sha256':'0'*64}).status_code==409
            assert (isolated/job_id/'generated'/'lyrics.json').exists()
            assert client.get(path+'/output',headers=AUTH).content==b'output'
            assert (isolated/job_id).exists()  # GET alone never acknowledges delivery
            for _ in range(2):
                response=client.post(path+'/ack',headers=AUTH,json=receipt)
                assert response.status_code==200, response.text
                assert response.json()['status']=='delivered'
                assert response.json()['cleanup_complete'] is True
                assert not (isolated/job_id).exists()
            assert (shared/'weights').read_bytes()==b'keep'
            assert client.get(path,headers=AUTH).json()['status']=='delivered'
            assert client.get(path+'/output',headers=AUTH).status_code==410
            assert upload(client,'song.mp4').json()['job_id']==job_id


def test_ack_failure_retries_after_restart_without_deleting_unacknowledged_job(isolated):
    import shutil
    for job_id, status in [('00000000-0000-0000-0000-000000000111','completed'),
                           ('00000000-0000-0000-0000-000000000222','completed')]:
        workspace=isolated/job_id;workspace.mkdir(); (workspace/'input').mkdir(); (workspace/'input'/'song.mp4').write_bytes(b'input')
        (workspace/'output').mkdir(); (workspace/'output'/'song_Karaoke.mp4').write_bytes(b'output')
        with api.db() as c:
            c.execute('INSERT INTO jobs(id,status,filename,size,created,updated,input_sha256,output,output_sha256,output_size) VALUES(?,?,?,?,?,?,?,?,?,?)',
                     (job_id,status,'song.mp4',5,1,time.time(),sha(b'input'),'song_Karaoke.mp4',sha(b'output'),6))
    received='00000000-0000-0000-0000-000000000111'; other='00000000-0000-0000-0000-000000000222'
    receipt={'output_sha256':sha(b'output'),'output_size':6}
    with TestClient(api.app) as client:
        with patch.object(api.shutil,'rmtree',side_effect=OSError('temporary failure')):
            assert client.post(f'/v1/jobs/{received}/ack',headers=AUTH,json=receipt).status_code==503
        assert client.get(f'/v1/jobs/{received}',headers=AUTH).json()['status']=='cleanup_pending'
        assert (isolated/received).exists()
    with patch.object(api,'RETENTION',0):
        with TestClient(api.app) as client:
            assert client.get(f'/v1/jobs/{received}',headers=AUTH).json()['status']=='delivered'
            assert not (isolated/received).exists()
            assert client.get(f'/v1/jobs/{other}/output',headers=AUTH).content==b'output'
            assert (isolated/other).exists()


def test_shared_gpu_oom_requeues_once_to_other_gpu(isolated):
    job_id,_,_=api.reserve('oom.mp4',1,'mp4','auto',sha(b'x'),sha(b'oom'))
    source=isolated/job_id/'input'/'oom.mp4';source.parent.mkdir(parents=True);source.write_bytes(b'x')
    with api.db() as c:c.execute("UPDATE jobs SET status='queued' WHERE id=?",(job_id,))
    assert api.take_job('1')==job_id
    with patch.object(api,'convert',side_effect=RuntimeError('CUDA out of memory')):
        api.run_job(job_id,'1',threading.Event())
    state=api.get_job(job_id)
    assert state['status']=='queued' and state['retry_count']==1 and state['preferred_gpu']=='0'
    assert api.take_job('1') is None
    assert api.take_job('0')==job_id
    with patch.object(api,'convert',side_effect=RuntimeError('CUDA out of memory')):
        api.run_job(job_id,'0',threading.Event())
    assert api.get_job(job_id)['status']=='failed'


def test_failed_job_does_not_block_other_jobs(isolated):
    def converter(source,work,config):
        if source.name=='broken.mp4':raise RuntimeError('unrecoverable missing audio')
        work.mkdir(parents=True,exist_ok=True);p=work/'ok.mp4';p.write_bytes(b'good');return p
    with patch.object(api,'convert',converter),patch.object(api,'validate_mp4',lambda path:None):
        with TestClient(api.app) as client:
            bad=upload(client,'broken.mp4').json()['job_id'];good=upload(client,'ok.mp4').json()['job_id']
            wait_for(client,bad,'failed');wait_for(client,good)
            assert client.get('/v1/jobs/'+good+'/output',headers=AUTH).content==b'good'


def test_32_song_queue_single_gpu_four_active_workers(isolated):
    release=threading.Event(); started=threading.Event(); seen=[]; lock=threading.Lock()
    def convert(source, work, config):
        with lock:
            seen.append(config['gpu'])
            if len(seen)==4: started.set()
        assert release.wait(20)
        work.mkdir(parents=True,exist_ok=True)
        result=work/'converted.mp4';result.write_bytes(b'converted');return result
    with patch.multiple(api,MAX_FILES=32,GPU_DEVICES=['0'],WORKERS_PER_GPU=4),patch.object(api,'convert',convert),patch.object(api,'validate_mp4',lambda p:None):
        with TestClient(api.app) as client:
            try:
                with ThreadPoolExecutor(max_workers=8) as pool:
                    results=list(pool.map(lambda n:upload(client,f'song{n}.mp4',str(n).encode()),range(32)))
                assert all(r.status_code==202 for r in results)
                assert started.wait(5)
                with api.db() as c:
                    counts=dict(c.execute('SELECT status,COUNT(*) FROM jobs GROUP BY status').fetchall())
                assert counts=={'processing':4,'queued':28}
                assert seen==['0']*4
                assert upload(client,'overflow.mp4',b'overflow').status_code==429
            finally: release.set()
            for r in results:wait_for(client,r.json()['job_id'],timeout=15)


def test_single_gpu_transient_oom_is_requeued_once(isolated):
    job_id,_,_=api.reserve('single.mp4',1,'mp4','auto',sha(b'x'),sha(b'single'))
    source=isolated/job_id/'input'/'single.mp4';source.parent.mkdir(parents=True);source.write_bytes(b'x')
    with api.db() as c:c.execute("UPDATE jobs SET status='queued' WHERE id=?",(job_id,))
    with patch.object(api,'GPU_DEVICES',['0']),patch.object(api,'convert',side_effect=RuntimeError('CUDA out of memory')):
        assert api.take_job('0')==job_id
        api.run_job(job_id,'0',threading.Event())
        state=api.get_job(job_id)
        assert state['status']=='queued' and state['retry_count']==1
        assert api.take_job('0')==job_id
        api.run_job(job_id,'0',threading.Event())
        assert api.get_job(job_id)['status']=='failed'


def test_review_required_is_not_published_or_mislabelled_failure(isolated):
    job_id,_,_=api.reserve('review.mp4',1,'mp4','auto',sha(b'x'),sha(b'review'))
    source=isolated/job_id/'input'/'review.mp4';source.parent.mkdir(parents=True);source.write_bytes(b'x')
    with api.db() as c:c.execute("UPDATE jobs SET status='queued' WHERE id=?",(job_id,))
    with patch.object(api,'convert',side_effect=api.NeedsReview('Unresolved content policy')):
        assert api.take_job('0')==job_id
        api.run_job(job_id,'0',threading.Event())
    state=api.get_job(job_id)
    assert state['status']=='needs_review' and not state['output']
