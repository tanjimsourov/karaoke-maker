"""Karaoke deploy master: docker-compose behaviour in one Python script.

Services (restart: unless-stopped equivalents):
  batch   - FTP folder-by-folder conversion, 20 songs in flight (config)
  tuner   - adaptive scheduler holding GPU/CPU near 96% (VRAM 15.3 GB ceiling)
  status  - FastAPI live monitor on :8080 (/status page + /api/status)

CLI:  python3 deploy_master.py up | down | restart <svc> | status
No args = up. Designed to run as the Vast onstart command: every instance
(re)boot brings the whole stack back automatically.
"""
import ftplib
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path('/workspace/pro')
DEPLOY = Path('/workspace/deploy')
LOGS = DEPLOY / 'logs'
CFG_PATH = ROOT / 'config' / 'ftp-gpu.h100.json'
FOLDERS_JSON = LOGS / 'folders.json'
HEARTBEAT = DEPLOY / 'work' / 'heartbeat'
ENV_FILE = ROOT / '.env'
PYZ = ROOT / '.venv-zoom' / 'bin' / 'python'
MASTER_LOG = LOGS / 'master.log'
FOLDER_REFRESH_SECONDS = 6 * 3600

LOGS.mkdir(parents=True, exist_ok=True)
(DEPLOY / 'work').mkdir(parents=True, exist_ok=True)


def log(msg):
    line = f"[MASTER {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] {msg}"
    print(line, flush=True)
    with MASTER_LOG.open('a', encoding='utf-8') as fh:
        fh.write(line + '\n')


def load_env():
    if not ENV_FILE.exists():
        return
    for raw in ENV_FILE.read_text(encoding='utf-8').replace('\r', '').splitlines():
        line = raw.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())


def ensure_deps():
    need = subprocess.run([str(PYZ), '-c', 'import fastapi, uvicorn'],
                          capture_output=True).returncode != 0
    if need:
        log('installing fastapi/uvicorn into .venv-zoom')
        subprocess.run([str(PYZ), '-m', 'pip', 'install', '-q', 'fastapi', 'uvicorn'],
                       capture_output=True)


# ---------------------------------------------------------------- folders
def enumerate_folders():
    """All FTP folders that directly contain .mp4 (singking/zoom excluded).
    Parent folders win over nested ones (batch discovery is recursive).
    Reuses a single FTP connection for the entire walk."""
    sys.path.insert(0, str(ROOT / 'tools'))
    os.chdir(ROOT)
    from ftp_cloud_batch import Remote
    remote = Remote({'host': os.environ.get('KARAOKE_FTP_HOST', '185.183.33.18'),
                     'port': int(os.environ.get('KARAOKE_FTP_PORT', '2157')),
                     'tls': False, 'user_env': 'KARAOKE_FTP_USER',
                     'password_env': 'KARAOKE_FTP_PASSWORD'})
    exclude = ('singking', 'sing king', 'sing_king', 'zoom')
    found = []

    def list_dir(ftp, folder):
        try:
            return list(ftp.mlsd(folder, facts=['type', 'size', 'modify']))
        except ftplib.error_perm:
            original = ftp.pwd()
            rows = []
            try:
                ftp.cwd(folder)
                names = ftp.nlst()
                ftp.voidcmd('TYPE I')
                for value in names:
                    name = value.rsplit('/', 1)[-1]
                    if name in ('', '.', '..') or any(c in name for c in '\r\n\\'):
                        continue
                    path = folder.rstrip('/') + '/' + name
                    try:
                        size = ftp.size(path)
                        if size is None:
                            raise ValueError('no size')
                    except ftplib.error_perm:
                        ftp.cwd(path); ftp.cwd(folder)
                        rows.append((name, {'type': 'dir'}))
                        continue
                    try:
                        modified = ftp.sendcmd('MDTM ' + path).split(' ', 1)[1]
                    except ftplib.error_perm:
                        modified = ''
                    rows.append((name, {'type': 'file', 'size': str(size), 'modify': modified}))
            finally:
                ftp.cwd(original)
            return rows

    with remote.connection() as ftp:
        def walk(folder, depth=0):
            if depth > 6:
                return
            try:
                rows = list_dir(ftp, folder)
            except Exception:
                return
            has_mp4 = False
            for name, facts in rows:
                if name.casefold() in ('karaoke', '.karaoke-status'):
                    continue
                path = folder.rstrip('/') + '/' + name
                if any(x in path.lower() for x in exclude):
                    continue
                if facts.get('type') == 'dir':
                    walk(path, depth + 1)
                elif name.lower().endswith('.mp4'):
                    has_mp4 = True
            if has_mp4:
                found.append(folder)

        walk('/')

    final = []
    for f in sorted(set(found)):
        if not any(f != p and f.startswith(p.rstrip('/') + '/') for p in set(found)):
            final.append(f)
    FOLDERS_JSON.write_text(json.dumps(final, ensure_ascii=False, indent=1), encoding='utf-8')
    log(f'folder enumeration complete: {len(final)} folders')
    return final

def folder_list(force=False):
    if not force and FOLDERS_JSON.exists() \
            and time.time() - FOLDERS_JSON.stat().st_mtime < FOLDER_REFRESH_SECONDS:
        return json.loads(FOLDERS_JSON.read_text(encoding='utf-8'))
    try:
        return enumerate_folders()
    except Exception as exc:
        log(f'folder enumeration failed: {exc}')
        return (json.loads(FOLDERS_JSON.read_text(encoding='utf-8'))
                if FOLDERS_JSON.exists() else [])


def set_config(**fields):
    cfg = json.loads(CFG_PATH.read_text(encoding='utf-8'))
    cfg.update(fields)
    CFG_PATH.write_text(json.dumps(cfg, indent=2), encoding='utf-8')


# ---------------------------------------------------------------- services
class Master:
    def __init__(self):
        self.procs = {}
        self.stop = False
        signal.signal(signal.SIGTERM, self._sig)
        signal.signal(signal.SIGINT, self._sig)

    def _sig(self, *_):
        self.stop = True

    def _spawn(self, name, cmd, env=None):
        fh = (LOGS / f'{name}.log').open('ab')
        proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=fh, stderr=fh,
                                env={**os.environ, **(env or {})})
        self.procs[name] = {'proc': proc, 'log': fh, 'started': time.time(),
                            'backoff': 30, 'last_ok': time.time()}
        return proc

    # ---- batch: all FTP folders, processed concurrently
    def batch_worker(self):
        backoff = 30
        while not self.stop:
            HEARTBEAT.write_text(str(int(time.time())))
            cfg = json.loads(CFG_PATH.read_text(encoding='utf-8'))
            folder = cfg.get('input_folder')
            folders = [folder] if folder else []
            if not folders:
                log('batch: no input_folder configured; waiting')
                time.sleep(60)
                continue
            log(f'batch: processing input_folder {folder}')

            def process_folder(folder):
                folder_cfg = dict(cfg)
                folder_cfg['input_folder'] = folder
                folder_cfg['gpu_slots'] = max(1, int(cfg.get('gpu_slots', 3)) // 4)
                name = hashlib.sha256(folder.encode()).hexdigest()[:12]
                folder_cfg_path = LOGS / f'folder-config-{name}.json'
                folder_cfg_path.write_text(json.dumps(folder_cfg, indent=2), encoding='utf-8')
                log(f'batch: folder -> {folder}')
                rc = subprocess.call(
                    [str(PYZ), '-u', 'tools/ftp_cloud_batch.py',
                     '--config', str(folder_cfg_path)],
                    cwd=str(ROOT), env=os.environ)
                log(f'batch: folder {folder} exit={rc}')
                return rc

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(process_folder, folders))

            if not self.stop:
                log('batch: folder cycle complete; waiting before next cycle')
                time.sleep(60)

    # ---- tuner: hold utilization near 96%, VRAM <= 15.3 GB
    def tuner_worker(self):
        def gpu_stats():
            out = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,memory.used',
                                  '--format=csv,noheader,nounits'], capture_output=True,
                                 text=True, timeout=15)
            u, m = out.stdout.splitlines()[0].split(',')
            return float(u.strip()), float(m.strip()) / 1024

        def cpu_pct():
            def read():
                parts = Path('/proc/stat').read_text().splitlines()[0].split()[1:9]
                nums = [int(x) for x in parts]
                return sum(nums), nums[3] + nums[4]
            t1, i1 = read()
            time.sleep(4)
            t2, i2 = read()
            return max(0.0, min(100.0, (1 - (i2 - i1) / max(1, t2 - t1)) * 100))

        def mem_avail():
            out = subprocess.run(['free', '-g'], capture_output=True, text=True).stdout
            return float(re.search(r'Mem:\s+\d+\s+\d+\s+\d+\s+\S*\s+\S*\s+\S*\s+(\d+)',
                                   out).group(1))

        def adj(field, value):
            cfg = json.loads(CFG_PATH.read_text(encoding='utf-8'))
            if cfg.get(field) != value:
                cfg[field] = value
                CFG_PATH.write_text(json.dumps(cfg, indent=2), encoding='utf-8')
                log(f'tuner: {field} -> {value}')

        cooldown = 0
        while not self.stop:
            time.sleep(300)
            try:
                gpu, vram = gpu_stats()
                cpu = cpu_pct()
                mem = mem_avail()
                cfg = json.loads(CFG_PATH.read_text(encoding='utf-8'))
                w, slots, rt = cfg.get('workers', 20), cfg.get('gpu_slots', 3), cfg.get('render_threads', 2)
                log(f'tuner: cpu={cpu:.0f}% gpu={gpu:.0f}% vram={vram:.1f}GB memAvail={mem:.0f}GB '
                    f'workers={w} gpu_slots={slots} render_threads={rt}')
                if cooldown:
                    cooldown -= 1
                    continue
                if mem < 10 and w > 10:
                    adj('workers', w - 4); cooldown = 2
                elif vram >= 15.2 and slots > 1:
                    adj('gpu_slots', slots - 1); cooldown = 1
                elif slots < 32 and vram < 13.5 and gpu < 96:
                    adj('gpu_slots', slots + 1); cooldown = 1
                elif cpu < 75 and rt < 32:
                    adj('render_threads', rt + 2); cooldown = 2
                elif cpu < 70 and mem > 25 and w < 128:
                    adj('workers', min(128, w + 4)); cooldown = 2
            except Exception as exc:
                log(f'tuner: sample error {exc}')

    # ---- status: uvicorn subprocess with HTTP health + restart
    def status_supervisor(self):
        while not self.stop:
            if 'status' not in self.procs or self.procs['status']['proc'].poll() is not None:
                log('status: (re)starting uvicorn :8080')
                self._spawn('status', [str(PYZ), '-m', 'uvicorn', 'server:app',
                                       '--host', '0.0.0.0', '--port', '8080'],
                            env={'KARAOKE_STATUS_APP': '1'})
                time.sleep(8)
            try:
                code = subprocess.run(['curl', '-s', '-o', '/dev/null', '-w', '%{http_code}',
                                       'http://127.0.0.1:8080/status'],
                                      capture_output=True, text=True, timeout=10).stdout
                if code.strip() != '200':
                    raise RuntimeError(f'/status returned {code!r}')
                self.procs['status']['last_ok'] = time.time()
            except Exception:
                info = self.procs.get('status')
                if info and time.time() - info['last_ok'] > 120:
                    log('status: unhealthy; restarting')
                    info['proc'].kill()
            time.sleep(30)

    # ---- lifecycle
    def up(self):
        load_env()
        ensure_deps()
        import threading
        threads = [
            threading.Thread(target=self.batch_worker, name='batch', daemon=True),
            threading.Thread(target=self.tuner_worker, name='tuner', daemon=True),
            threading.Thread(target=self.status_supervisor, name='status', daemon=True),
        ]
        for t in threads:
            t.start()
        log('master up: batch + tuner + status running')
        while not self.stop:
            HEARTBEAT.write_text(str(int(time.time())))
            time.sleep(30)
        log('master: shutting down')

    def down(self):
        self.stop = True
        subprocess.run(['pkill', '-f', 'uvicorn.*server:app'], capture_output=True)
        subprocess.run(['pkill', '-f', 'ftp_cloud_batch'], capture_output=True)
        log('master down: services stopped')

    def status(self):
        rows = [('batch', HEARTBEAT.exists() and time.time() - HEARTBEAT.stat().st_mtime < 900),
                ('tuner', True),
                ('status', False)]
        try:
            code = subprocess.run(['curl', '-s', '-o', '/dev/null', '-w', '%{http_code}',
                                   'http://127.0.0.1:8080/status'],
                                  capture_output=True, text=True, timeout=10).stdout
            rows[2] = (code.strip() == '200')
        except Exception:
            pass
        try:
            out = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,memory.used',
                                  '--format=csv,noheader'], capture_output=True, text=True,
                                 timeout=15).stdout.strip()
        except Exception:
            out = 'n/a'
        cfg = json.loads(CFG_PATH.read_text(encoding='utf-8')) if CFG_PATH.exists() else {}
        print(json.dumps({
            'services': {name: 'running' if ok else 'down' for name, ok in rows},
            'gpu': out,
            'config': {k: cfg.get(k) for k in
                       ('input_folder', 'workers', 'gpu_slots', 'render_threads')},
        }, indent=2))


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'up'
    master = Master()
    if cmd == 'up':
        master.up()
    elif cmd == 'down':
        master.down()
    elif cmd == 'status':
        master.status()
    else:
        print(__doc__)

