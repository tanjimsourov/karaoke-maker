import json
import os
from pathlib import Path
import subprocess
import sys
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

def test_resource_split_and_affinity():
    from unified.resources import plan
    p = plan(list(range(128)))
    assert p['k2']['cpu'] == 7.68 and p['karaoke']['cpu'] == 23.36
    assert p['k2']['memory'] == 30936000000 and p['karaoke']['memory'] == 94097000000
    assert len(p['k2']['affinity']) == 8 and len(p['karaoke']['affinity']) == 24
    assert not set(p['k2']['affinity']) & set(p['karaoke']['affinity'])
    assert p['reserve']['affinity'] == [32]


def test_gateway_routes_and_no_cleartext_secret_file(tmp_path):
    from unified.gateway import make_config
    value = make_config('abc@%123456789', '127.0.0.1:8081', '127.0.0.1:8090', tmp_path, 8443)
    assert 'location = /process' in value and '/v1/chat/completions' in value
    assert 'location = /check' in value and 'proxy_request_buffering off' in value
    assert 'return 401' in value and 'ssl_certificate' in value
    assert 'location /v1/jobs' in value
    with pytest.raises(ValueError):
        make_config('bad";token', '127.0.0.1:8081','127.0.0.1:8090', tmp_path, 8443)


def test_tls_certificate_has_correct_ip_and_is_trusted(tmp_path):
    from unified.gateway import create_tls
    ca, cert, key = create_tls(tmp_path, '158.181.52.18')
    subprocess.run(['openssl','verify','-CAfile',str(ca),'-verify_ip','158.181.52.18',str(cert)],check=True,capture_output=True)
    assert key.stat().st_mode & 0o077 == 0
    before=cert.read_bytes()
    assert create_tls(tmp_path,'158.181.52.18')[1].read_bytes()==before
    with pytest.raises(ValueError):create_tls(tmp_path,'127.0.0.1')


def test_optional_stage_errors_are_recorded_but_required_stages_fail(tmp_path):
    from tools.stage_metrics import optional_call
    def fail(): raise RuntimeError('audit failure')
    assert optional_call(tmp_path,'audio_comparison',fail,enabled=True) is None
    row=json.loads((tmp_path/'skipped-stages.jsonl').read_text())
    assert row['stage']=='audio_comparison' and row['error']=='audit failure'
    with pytest.raises(RuntimeError):optional_call(tmp_path,'render',fail,enabled=True)
    with pytest.raises(RuntimeError):optional_call(tmp_path,'audio_comparison',fail,enabled=False)


def test_compose_limits_and_no_backend_public_ports():
    cfg=yaml.safe_load((ROOT/'compose.unified.yml').read_text())['services']
    assert cfg['karaoke']['cpus']==4.38 and cfg['k2']['cpus']==1.44
    assert cfg['karaoke']['mem_limit']=='23360000000b' and cfg['k2']['mem_limit']=='7680000000b'
    assert not cfg['karaoke'].get('ports') and not cfg['k2'].get('ports')
    assert cfg['gateway']['ports']
    assert cfg['karaoke']['environment']['BATCH_WORKERS_PER_GPU']=='4'
    assert cfg['karaoke']['environment']['BATCH_MAX_FILES']=='32'


def test_automatic_export_and_warning_metadata():
    from batch_api import pipeline
    text=(ROOT/'batch_api/pipeline.py').read_text()
    assert "'--automatic-export'" in text and "'--resilient-export'" in text
    assert pipeline.evidence(ROOT/'nonexistent-workspace')['review_required'] is False


def test_real_https_gateway_streams_upload_and_checks_all_routes(tmp_path):
    import http.server
    import socket
    import threading
    import time
    import requests
    import shutil
    if not shutil.which('nginx') or not shutil.which('openssl'):pytest.skip('nginx and openssl required')
    from unified.gateway import create_tls,make_config
    token='CaseSensitive@%123456789'
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            result=json.dumps({'path':self.path,'auth':self.headers.get('Authorization')}).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(result)));self.end_headers();self.wfile.write(result)
        def do_POST(self):
            data=self.rfile.read(int(self.headers['Content-Length']))
            result=json.dumps({'path':self.path,'body':data.decode(),'auth':self.headers.get('Authorization')}).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(result)));self.end_headers();self.wfile.write(result)
        def log_message(self,*args):pass
    backend=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=backend.serve_forever,daemon=True).start()
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    ca,cert,key=create_tls(tmp_path,'127.0.0.1')
    addr='127.0.0.1:'+str(backend.server_port)
    cfg=tmp_path/'nginx.conf';cfg.write_text(make_config(token,addr,addr,tmp_path,port))
    subprocess.run(['nginx','-t','-c',str(cfg)],check=True,capture_output=True)
    proc=subprocess.Popen(['nginx','-c',str(cfg),'-g','daemon off;'],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    url=f'https://127.0.0.1:{port}'
    auth={'Authorization':'Bearer '+token}
    try:
        deadline=time.monotonic()+5
        while True:
            try:
                assert requests.get(url+'/check',verify=str(ca),timeout=1).status_code==401;break
            except requests.ConnectionError:
                if time.monotonic()>deadline:raise
                time.sleep(.05)
        assert requests.get(url+'/check',headers={'Authorization':'Bearer '+token.lower()},verify=str(ca),timeout=3).status_code==401
        assert requests.get(url+'/check',headers=auth,verify=str(ca),timeout=3).json()['path']=='/health'
        assert requests.get(url+'/health',headers=auth,verify=str(ca),timeout=3).json()['path']=='/health'
        assert requests.post(url+'/process',headers=auth,json={'messages':[{'role':'user','content':'hello'}]},verify=str(ca),timeout=3).json()['path']=='/v1/chat/completions'
        r=requests.post(url+'/v1/jobs/upload',headers=auth,data=b'a'*1000000,verify=str(ca),timeout=3)
        assert r.status_code==200 and r.json()['body']=='a'*1000000
        assert r.json()['path']=='/v1/jobs/upload' and r.json()['auth']==auth['Authorization']
        assert requests.get(url+'/v1/jobs/foo/output',headers=auth,verify=str(ca),timeout=3).json()['path']=='/v1/jobs/foo/output'
        assert requests.get(url+'/unexpected',headers=auth,verify=str(ca),timeout=3).status_code==404
        assert requests.get(url+'/process',headers=auth,verify=str(ca),timeout=3).status_code==403
    finally:
        proc.terminate();proc.wait(timeout=5);backend.shutdown();backend.server_close()


def test_transient_disk_pressure_is_retriable():
    from batch_api.client import RETRYABLE
    assert 507 in RETRYABLE


def test_optional_corrupt_evidence_does_not_block_delivery(tmp_path):
    from batch_api.pipeline import evidence
    (tmp_path/'delivery-verification.json').write_text('truncated')
    result=evidence(tmp_path)
    assert result['review_required'] is False
    assert result['warnings'][0]['stage']=='delivery_verification'
