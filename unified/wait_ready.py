"""Wait for both services, then authenticate over TLS with IP verification."""
import argparse
import http.client
import os
from pathlib import Path
import socket
import ssl
import time
from unified.supervise import load_env, ready
from unified.ports import load_runtime_port


def check_tls(ip,port,token,ca,route):
    ctx=ssl.create_default_context(cafile=str(ca) if ca else None)
    with socket.create_connection(('127.0.0.1',port),timeout=5) as raw:
        with ctx.wrap_socket(raw,server_hostname=ip) as conn:
            conn.sendall(f'GET {route} HTTP/1.1\r\nHost: {ip}\r\nAuthorization: Bearer {token}\r\nConnection: close\r\n\r\n'.encode('ascii'))
            response=http.client.HTTPResponse(conn);response.begin()
            return response.status==200


def main():
    p=argparse.ArgumentParser();p.add_argument('--timeout',type=int,default=3600);a=p.parse_args()
    load_runtime_port()
    load_env('.env.unified');load_env('.env.unified.secret')
    end=time.monotonic()+a.timeout
    ip=os.environ.get('UNIFIED_PUBLIC_IP','158.181.52.18');port=int(os.environ.get('UNIFIED_HTTPS_PORT','8443'))
    ca=Path(os.environ.get('UNIFIED_TLS_DIR','unified-runtime/tls'))/'ca.pem'
    if os.environ.get('TLS_CERT_FILE'):ca=None
    last=None
    while time.monotonic()<end:
        status=(ready(8090),ready(8081))
        if status!=last:print('K2 ready:',status[0],'Karaoke ready:',status[1],flush=True);last=status
        if all(status):
            try:
                if all(check_tls(ip,port,os.environ['UNIFIED_API_KEY'],ca,r) for r in ('/check','/health')):
                    print('Both APIs passed local authenticated HTTPS readiness.',flush=True);return
            except (OSError,http.client.HTTPException):pass
        time.sleep(5)
    raise SystemExit('Readiness timed out. Check /check and /health, GPU availability, dependencies and port configuration. Runtime log retention is disabled.')

if __name__=='__main__':main()
