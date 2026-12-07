"""Client behavior tests. Real files, no remote credentials or GPU dependency."""
import hashlib
import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from batch_api import client


def sha(data):
    return hashlib.sha256(data).hexdigest()


def test_twenty_songs_in_flight_and_correct_folder_mapping(tmp_path):
    folders = [tmp_path/'folder1', tmp_path/'folder2']
    for folder in folders:
        folder.mkdir()
        (folder/'nested').mkdir()
        (folder/'nested'/'ignored.mp4').write_bytes(b'ignore')
        for i in range(10):
            (folder/f'Song{i}.MP4').write_bytes(str(i).encode())
    gate = threading.Barrier(20, timeout=8)
    lock = threading.Lock()
    seen = []
    def run(source, out, settings):
        with lock:
            seen.append((source,out))
        gate.wait()
        out.mkdir(exist_ok=True)
        (out/(source.stem+'_Karaoke.mp4')).write_bytes(source.read_bytes())
        return True
    with patch.object(client,'run_file',run):
        result = client.process_folders(folders, {'parallel':20,'source_type':'mp4'})
    assert result == 0
    assert len(seen) == 20
    assert all(out==source.parent/'karaoke' for source,out in seen)
    assert all(len(list((folder/'karaoke').glob('*.mp4')))==10 for folder in folders)


def test_case_insensitive_collision_is_rejected_before_upload(tmp_path):
    folder = tmp_path/'folder1'; folder.mkdir()
    (folder/'Song.mp4').write_bytes(b'a')
    (folder/'song.MP4').write_bytes(b'b')
    with patch.object(client,'run_file',side_effect=AssertionError('must not upload')):
        assert client.process_folders([folder], {'parallel':20,'source_type':'mp4'}) == 1


class Response:
    def __init__(self, *, body=b'', data=None, status=200):
        self.body,self.data,self.status_code = body,data,status
        self.headers = {}
    def raise_for_status(self):
        if self.status_code>=400:
            import requests
            raise requests.HTTPError(str(self.status_code),response=self)
    def json(self): return self.data
    def iter_content(self,chunk_size): yield self.body
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def close(self): pass


class Session:
    def __init__(self, payload=b'rendered', expected=None):
        self.payload,self.expected = payload,expected or sha(payload)
        self.headers={};self.uploads=0
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def post(self,url,**kwargs):
        if url.endswith('/ack'):
            assert kwargs['json']=={'output_sha256':self.expected,'output_size':len(self.payload)}
            return Response(data={'status':'delivered','cleanup_complete':True})
        self.uploads+=1
        assert kwargs['data'].read()==b'input'
        assert kwargs['headers']['X-Input-SHA256']==sha(b'input')
        assert len(kwargs['headers']['Idempotency-Key'])==64
        return Response(data={'job_id':'demo','status':'queued'},status=202)
    def get(self,url,**kwargs):
        if url.endswith('/output'): return Response(body=self.payload)
        if url.endswith('/evidence'): return Response(data={'review_required':True,'stage_metrics':[]})
        return Response(data={'status':'completed','input_sha256':sha(b'input'),
                              'output_sha256':self.expected,'output_size':len(self.payload),
                              'review_required':True,'evidence_url':'/v1/jobs/demo/evidence'})


def settings():
    return {'api':'http://127.0.0.1:8081','token':'test','parallel':20,'source_type':'mp4',
            'language':'auto','poll_seconds':0.01,'timeout_seconds':10,'retry_failed':False}


def test_hash_verified_download_and_resume_without_reupload(tmp_path):
    source=tmp_path/'Song.mp4';source.write_bytes(b'input');out=tmp_path/'karaoke'
    session=Session()
    with patch.object(client.requests,'Session',return_value=session):
        assert client.run_file(source,out,settings())
        assert client.run_file(source,out,settings())
    assert session.uploads==1
    assert (out/'Song_Karaoke.mp4').read_bytes()==b'rendered'
    state=json.loads(next((out/'.karaoke-state').glob('*.json')).read_text())
    assert state['status']=='saved' and state['review_required'] is True


def test_checksum_mismatch_does_not_publish_partial_file(tmp_path):
    source=tmp_path/'Song.mp4';source.write_bytes(b'input');out=tmp_path/'karaoke'
    with patch.object(client.requests,'Session',return_value=Session(expected='0'*64)):
        with pytest.raises(ValueError,match='checksum'):
            client.run_file(source,out,settings())
    assert not (out/'Song_Karaoke.mp4').exists()
    assert not list(out.glob('*.part'))


def test_existing_untracked_file_is_not_overwritten(tmp_path):
    source=tmp_path/'Song.mp4';source.write_bytes(b'input');out=tmp_path/'karaoke';out.mkdir()
    target=out/'Song_Karaoke.mp4';target.write_bytes(b'original')
    with patch.object(client.requests,'Session',side_effect=AssertionError('must not upload')):
        with pytest.raises(FileExistsError):
            client.run_file(source,out,settings())
    assert target.read_bytes()==b'original'


def test_ack_only_after_local_save_and_retry_without_reupload(tmp_path):
    source=tmp_path/'Song.mp4';source.write_bytes(b'input');out=tmp_path/'karaoke'
    target=out/'Song_Karaoke.mp4'
    class AckSession(Session):
        acknowledgements=0
        def post(self,url,**kwargs):
            if not url.endswith('/ack'):return super().post(url,**kwargs)
            assert target.read_bytes()==self.payload
            assert kwargs['json']=={'output_sha256':sha(self.payload),'output_size':len(self.payload)}
            self.acknowledgements+=1
            return Response(data={'status':'delivered','cleanup_complete':True})
    session=AckSession()
    with patch.object(client.requests,'Session',return_value=session):
        assert client.run_file(source,out,settings())
        assert client.run_file(source,out,settings())
    assert session.uploads==1 and session.acknowledgements==1
    state=json.loads(next((out/'.karaoke-state').glob('*.json')).read_text())
    assert state['status']=='saved' and state['cleanup_complete'] is True


def test_saved_file_with_failed_ack_retries_ack_on_next_run(tmp_path):
    source=tmp_path/'Song.mp4';source.write_bytes(b'input');out=tmp_path/'karaoke'
    class AckSession(Session):
        fail=True
        acknowledgements=0
        def post(self,url,**kwargs):
            if not url.endswith('/ack'):return super().post(url,**kwargs)
            self.acknowledgements+=1
            return Response(status=403) if self.fail else Response(data={'status':'delivered','cleanup_complete':True})
    session=AckSession()
    with patch.object(client.requests,'Session',return_value=session):
        with pytest.raises(Exception):client.run_file(source,out,settings())
        assert (out/'Song_Karaoke.mp4').read_bytes()==b'rendered'
        session.fail=False
        assert client.run_file(source,out,settings())
    assert session.uploads==1 and session.acknowledgements==2


def test_partial_folder_fills_twenty_slots_from_next_and_refills(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    folders=[tmp_path/'folder1',tmp_path/'folder2']
    for folder,n in zip(folders,(6,19)):
        folder.mkdir()
        for i in range(n):(folder/f'{i:02d}.mp4').write_bytes(b'song')
    started=[]; lock=threading.Lock(); full=threading.Event(); refill=threading.Event(); release=threading.Event()
    def run(source,out,settings):
        with lock:
            started.append(source);index=len(started)
            if index==20:full.set()
            if index==21:refill.set()
        if index==1:assert full.wait(8)
        else:assert release.wait(10)
        return True
    with patch.object(client,'run_file',run):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(client.process_folders,folders,{'parallel':20,'source_type':'mp4'})
            try:
                assert full.wait(8)
                assert sum(p.parent==folders[0] for p in started[:20])==6
                assert sum(p.parent==folders[1] for p in started[:20])==14
                assert refill.wait(8)  # next song starts before the rest of first wave finishes
            finally:release.set()
            assert future.result(timeout=12)==0
    assert len(started)==25


def test_32_song_client_batch_spans_folders(tmp_path):
    folders=[tmp_path/'folder1',tmp_path/'folder2']
    for folder,n in zip(folders,(6,26)):
        folder.mkdir()
        for i in range(n):(folder/f'{i:02}.mp4').write_bytes(b'input')
    gate=threading.Barrier(32,timeout=10)
    seen=[]; lock=threading.Lock()
    def run(source,out,settings):
        with lock:seen.append((source,out))
        gate.wait();return True
    with patch.object(client,'run_file',run):
        assert client.process_folders(folders,{'parallel':32,'source_type':'mp4'})==0
    assert len(seen)==32 and sum(source.parent==folders[0] for source,out in seen)==6
    assert all(out==source.parent/'karaoke' for source,out in seen)


def test_benchmark_does_not_count_existing_state_as_fresh(tmp_path):
    import hashlib,json
    from unittest.mock import patch
    folder=tmp_path/'input';folder.mkdir()
    source=folder/'one.mp4';source.write_bytes(b'fixture')
    out=folder/'karaoke';state=out/'.karaoke-state';state.mkdir(parents=True)
    key=hashlib.sha256(source.name.casefold().encode()).hexdigest()
    (state/(key+'.json')).write_text('{}')
    report=tmp_path/'benchmark.json'
    with patch.object(client,'run_file',return_value=True):
        rc=client.process_folders([folder],{'parallel':1,'source_type':'mp4','completed_csv':tmp_path/'completed.csv','benchmark_report':report})
    assert rc==0
    result=json.loads(report.read_text())
    assert result['verified_deliveries']==1 and result['deliveries_without_prior_local_state']==0
    assert result['target_32_fresh_deliveries_met'] is False
