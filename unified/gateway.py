"""Generate a private IP-SAN TLS certificate and authenticated streaming nginx gateway."""
from pathlib import Path
import ipaddress
import os
import re
import signal
import subprocess
import tempfile
import http.client
import socket
import ssl
import sys


def run(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def create_tls(directory, ip):
    ip = str(ipaddress.IPv4Address(ip))
    directory = Path(directory).resolve(); directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    ca, ca_key = directory/'ca.pem', directory/'ca.key'
    cert, key = directory/'server.pem', directory/'server.key'
    if all(p.is_file() for p in (ca,ca_key,cert,key)):
        # Refuse silent trust reset or a changed IP; reuse original CA on restarts.
        try:
            run('openssl','verify','-CAfile',str(ca),'-verify_ip',ip,str(cert))
        except subprocess.CalledProcessError as exc:
            raise ValueError('Existing TLS material does not verify for configured IP or has expired; rotate explicitly') from exc
        return ca,cert,key
    if any(p.exists() for p in (ca,ca_key,cert,key)):
        raise ValueError('Incomplete TLS material; recover the original private CA before starting')
    oldmask=os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            d=Path(tmp)
            run('openssl','req','-x509','-newkey','rsa:3072','-nodes','-days','3650','-sha256','-subj','/CN=Unified AI private CA',
                '-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign',
                '-keyout',str(d/'ca.key'),'-out',str(d/'ca.pem'))
            run('openssl','req','-newkey','rsa:2048','-nodes','-subj','/CN='+ip,'-keyout',str(d/'server.key'),'-out',str(d/'server.csr'))
            (d/'ext').write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:'+ip+'\n')
            run('openssl','x509','-req','-in',str(d/'server.csr'),'-CA',str(d/'ca.pem'),'-CAkey',str(d/'ca.key'),'-CAcreateserial','-days','365','-sha256','-extfile',str(d/'ext'),'-out',str(d/'server.pem'))
            run('openssl','verify','-CAfile',str(d/'ca.pem'),'-verify_ip',ip,str(d/'server.pem'))
            for f in ('ca.pem','ca.key','server.pem','server.key'): (d/f).replace(directory/f)
    finally: os.umask(oldmask)
    return ca,cert,key


def make_config(token, karaoke, k2, directory, port, *, cert=None, key=None, docker_dns=False):
    # nginx syntax-safe, case-sensitive bearer check. Never log the header.
    if token=='replace-with-a-long-private-token' or not re.fullmatch(r'[A-Za-z0-9@%_+=.!~-]{12,256}',token):
        raise ValueError('API secret must be 12-256 safe ASCII characters')
    if not all(re.fullmatch(r'[A-Za-z0-9_.-]+:[0-9]{1,5}',x) for x in (karaoke,k2)):
        raise ValueError('Invalid backend address')
    if not 1 <= int(port) <= 65535: raise ValueError('Invalid gateway port')
    directory=Path(directory).resolve()
    cert=Path(cert or directory/'server.pem').resolve(); key=Path(key or directory/'server.key').resolve()
    for path in (directory,cert,key):
        if not re.fullmatch(r'[A-Za-z0-9_./-]+',str(path)): raise ValueError('Unsupported nginx path')
    resolver='resolver 127.0.0.11 valid=10s ipv6=off;' if docker_dns else ''
    # A case-sensitive regex is necessary: string keys in nginx map are case-insensitive.
    auth_pattern=re.escape('Bearer '+token).replace(r'\ ',r'\x20')
    # Python escapes spaces and punctuation; nginx parses unquoted/quoted regex
    # escapes differently. Keep token alphabet restricted and use an anchored PCRE.
    auth_pattern='Bearer\\x20'+''.join(c if c.isalnum() or c in '@%_=-' else '\\x%02x'%ord(c) for c in token)
    return f'''worker_processes 1;
pid {directory}/nginx.pid;
error_log /dev/null emerg;
events {{ worker_connections 1024; }}
http {{
    access_log off;
    client_body_in_file_only off;
    client_body_temp_path {directory}/client-body;
    proxy_temp_path {directory}/proxy-temp;
    fastcgi_temp_path {directory}/fastcgi-temp;
    uwsgi_temp_path {directory}/uwsgi-temp;
    scgi_temp_path {directory}/scgi-temp;
    map $http_authorization $authorized {{
        default 0;
        ~^{auth_pattern}$ 1;
    }}
    {resolver}
    server {{
        listen {port} ssl;
        server_name _;
        ssl_certificate {cert};
        ssl_certificate_key {key};
        ssl_protocols TLSv1.2 TLSv1.3;
        server_tokens off;
        if ($authorized = 0) {{ return 401; }}
        client_max_body_size 4097m;
        client_body_timeout 3600s;
        send_timeout 3600s;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $proxy_host;
        proxy_set_header Authorization $http_authorization;
        proxy_set_header X-Forwarded-For "";
        proxy_set_header X-Real-IP "";
        proxy_set_header Forwarded "";
        proxy_set_header Referer "";
        proxy_set_header Cookie "";
        proxy_hide_header Cache-Control;
        proxy_hide_header Expires;
        proxy_ignore_headers X-Accel-Buffering;
        add_header Cache-Control "no-store" always;
        proxy_cache off;
        proxy_store off;
        proxy_max_temp_file_size 0;
        proxy_request_buffering off;
        proxy_buffering off;
        proxy_read_timeout 14400s;
        proxy_send_timeout 3600s;
        set $karaoke_backend {karaoke};
        set $k2_backend {k2};
        location = /process {{
            limit_except POST {{ deny all; }}
            client_max_body_size 16m;
            proxy_pass http://$k2_backend/v1/chat/completions;
        }}
        location = /check {{
            limit_except GET {{ deny all; }}
            proxy_pass http://$k2_backend/health;
        }}
        location = /v1/chat/completions {{
            limit_except POST {{ deny all; }}
            client_max_body_size 16m;
            proxy_pass http://$k2_backend$request_uri;
        }}
        location = /v1/models {{ proxy_pass http://$k2_backend$request_uri; }}
        location = /health {{ proxy_pass http://$karaoke_backend/health; }}
        location /v1/jobs {{ proxy_pass http://$karaoke_backend$request_uri; }}
        location / {{ return 404; }}
    }}
}}
'''


def main():
    d=Path(os.environ.get('UNIFIED_TLS_DIR','unified-runtime/tls')).resolve(); d.mkdir(parents=True,exist_ok=True,mode=0o700)
    token=os.environ['UNIFIED_API_KEY']
    cert,key=os.environ.get('TLS_CERT_FILE'),os.environ.get('TLS_KEY_FILE')
    if bool(cert)!=bool(key): raise ValueError('Set both TLS_CERT_FILE and TLS_KEY_FILE')
    if not cert:
        ca,cert,key=create_tls(d,os.environ.get('UNIFIED_PUBLIC_IP','158.181.52.18'))
        print('Private CA for clients:',ca,flush=True)
    # The persistent directory is for TLS identity only. The generated
    # config contains the shared secret; all nginx runtime state lives in
    # a private Linux shared-memory directory, not the certificate volume.
    # Do not silently fall back to persistent disk if /dev/shm is unavailable.
    if not Path('/dev/shm').is_dir():
        raise RuntimeError('RAM-backed /dev/shm is required for the API gateway')
    with tempfile.TemporaryDirectory(prefix='unified-nginx-', dir='/dev/shm') as tmp:
        runtime=Path(tmp)
        # The nginx worker may run under a different unprivileged UID.
        # Permit traversal only; the config remains mode 0600.
        runtime.chmod(0o711)
        config=make_config(token,os.environ.get('KARAOKE_UPSTREAM','127.0.0.1:8081'),os.environ.get('K2_UPSTREAM','127.0.0.1:8090'),runtime,int(os.environ.get('UNIFIED_HTTPS_PORT','8443')),cert=cert,key=key,docker_dns=os.environ.get('UNIFIED_DOCKER_DNS')=='1')
        cfg=runtime/'nginx.conf'
        fd=os.open(cfg,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as f: f.write(config)
        command=['nginx','-e','/dev/null','-c',str(cfg)]
        subprocess.run(command+['-t','-q'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        proc=subprocess.Popen(command+['-g','daemon off;'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        def stop_gateway(*_):
            if proc.poll() is None:
                proc.terminate()
        for sig in (signal.SIGTERM,signal.SIGINT):
            signal.signal(sig,stop_gateway)
        try:
            code=proc.wait()
        finally:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill();proc.wait()
        if code:
            raise SystemExit(code)

def check_ready():
    """Verify both authenticated HTTPS routes locally, including IP SAN."""
    ip=os.environ.get('UNIFIED_PUBLIC_IP','158.181.52.18')
    port=int(os.environ.get('UNIFIED_HTTPS_PORT','8443'))
    ca=Path(os.environ.get('UNIFIED_TLS_DIR','unified-runtime/tls'))/'ca.pem'
    try:
        ctx=ssl.create_default_context(cafile=None if os.environ.get('TLS_CERT_FILE') else str(ca))
        for route in ('/check','/health'):
            with socket.create_connection(('127.0.0.1',port),timeout=5) as raw:
                with ctx.wrap_socket(raw,server_hostname=ip) as conn:
                    request=f'GET {route} HTTP/1.1\r\nHost: {ip}\r\nAuthorization: Bearer {os.environ["UNIFIED_API_KEY"]}\r\nConnection: close\r\n\r\n'
                    conn.sendall(request.encode('ascii'))
                    response=http.client.HTTPResponse(conn);response.begin()
                    if response.status!=200:return 1
        return 0
    except (OSError,http.client.HTTPException,KeyError,ValueError):
        return 1


if __name__=='__main__':
    if sys.argv[1:]==['--check']:raise SystemExit(check_ready())
    main()
