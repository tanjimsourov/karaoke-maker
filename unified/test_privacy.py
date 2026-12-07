"""Regression checks for API-only data handling, no live GPU required."""
import http.server
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest
import requests
import yaml

from unified.gateway import create_tls, make_config

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'PrivateTest@%123456789'


def test_gateway_privacy_directives(tmp_path):
    config = make_config(TOKEN, '127.0.0.1:8081', '127.0.0.1:8090', tmp_path, 8443)
    for directive in ('error_log /dev/null', 'access_log off;', 'proxy_cache off;',
                      'proxy_store off;', 'proxy_max_temp_file_size 0;',
                      'proxy_request_buffering off;', 'proxy_buffering off;',
                      'proxy_ignore_headers X-Accel-Buffering',
                      'add_header Cache-Control "no-store" always;',
                      'proxy_set_header X-Forwarded-For "";',
                      'proxy_set_header X-Real-IP "";',
                      'proxy_set_header Forwarded "";'):
        assert directive in config, directive


def test_compose_no_persistent_service_logs():
    services = yaml.safe_load((ROOT / 'compose.unified.yml').read_text())['services']
    for name in ('k2', 'karaoke', 'gateway'):
        assert services[name]['logging']['driver'] == 'none', name


def test_native_and_k2_disable_runtime_logging_and_prompt_reuse():
    supervisor = (ROOT / 'unified/supervise.py').read_text()
    launcher = (ROOT / 'unified/launch_native.sh').read_text()
    assert 'stdout=subprocess.DEVNULL' in supervisor
    assert 'stderr=subprocess.DEVNULL' in supervisor
    assert '(name+\'.log\')' not in supervisor
    assert 'supervisor.log' not in launcher
    assert '--no-access-log' in (ROOT / 'batch_api/start.sh').read_text()
    k2 = (ROOT / 'unified/k2_start.sh').read_text()
    for flag in ('--log-disable', '--no-cache-prompt', '--cache-ram 0', '--no-slots'):
        assert flag in k2, flag


def test_https_gateway_does_not_log_request_on_backend_error(tmp_path):
    if not shutil.which('nginx') or not shutil.which('openssl'):
        pytest.skip('nginx and openssl required')
    if not Path('/dev/shm').is_dir():
        pytest.skip('Linux shared memory directory required')
    # Real gateway process, local HTTPS, actual backend connection. The fake
    # backend deliberately fails one request, exercising nginx error logging.
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            result = b'ready'
            self.send_response(200)
            self.send_header('Content-Length', str(len(result)))
            self.send_header('Cache-Control', 'public, max-age=86400')
            self.end_headers()
            self.wfile.write(result)

        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            if body == b'private-failure-marker':
                self.close_connection = True
                return
            assert not self.headers.get('X-Forwarded-For')
            assert not self.headers.get('X-Real-IP')
            assert not self.headers.get('Forwarded')
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-Accel-Buffering', 'yes')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    backend = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    ca, _, _ = create_tls(tmp_path, '127.0.0.1')
    addr = f'127.0.0.1:{backend.server_port}'
    env = {**os.environ, 'UNIFIED_API_KEY': TOKEN, 'UNIFIED_TLS_DIR': str(tmp_path),
           'UNIFIED_PUBLIC_IP': '127.0.0.1', 'UNIFIED_HTTPS_PORT': str(port),
           'KARAOKE_UPSTREAM': addr, 'K2_UPSTREAM': addr}
    # No real API keys or requests to the rental.
    proc = subprocess.Popen([sys.executable, '-m', 'unified.gateway'], cwd=ROOT,
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    base = f'https://127.0.0.1:{port}'
    auth = {'Authorization': 'Bearer '+TOKEN}
    try:
        end = time.monotonic()+8
        while True:
            try:
                response = requests.get(base+'/check', headers=auth, verify=str(ca), timeout=1)
                assert response.status_code == 200
                break
            except requests.ConnectionError:
                if time.monotonic() > end or proc.poll() is not None:
                    pytest.fail('gateway failed to become ready')
                time.sleep(.05)
        assert response.headers['Cache-Control'] == 'no-store'
        assert requests.get(base+'/check?secret=private-query-marker', verify=str(ca), timeout=2).status_code == 401
        assert requests.get(base+'/slots', headers=auth, verify=str(ca), timeout=2).status_code == 404
        body = b'private-song-marker'*100000
        headers = {**auth, 'X-Forwarded-For':'192.0.2.1', 'X-Real-IP':'192.0.2.1', 'Forwarded':'for=192.0.2.1'}
        r = requests.post(base+'/v1/jobs/upload', headers=headers, data=body, verify=str(ca), timeout=5)
        assert r.status_code == 200 and r.content == body
        assert r.headers['Cache-Control'] == 'no-store'
        r = requests.post(base+'/process?secret=private-query-marker', headers=auth,
                          data=b'private-failure-marker', verify=str(ca), timeout=5)
        assert r.status_code == 502
        assert r.headers['Cache-Control'] == 'no-store'
    finally:
        proc.terminate()
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate(timeout=3)
        backend.shutdown()
        backend.server_close()
    assert b'private-query-marker' not in stdout+stderr
    assert b'private-failure-marker' not in stdout+stderr
    assert b'private-song-marker' not in stdout+stderr
    assert b'upstream prematurely closed' not in stdout+stderr
    # Persistent TLS directory contains only identity material, not proxy
    # config, body buffers, PID files, or access/error logs.
    assert {p.name for p in tmp_path.iterdir()} == {'ca.pem','ca.key','server.pem','server.key'}
