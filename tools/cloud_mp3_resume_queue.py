"""Resume a Danish-first FTP MP3 queue; keep per-song state on mounted Drive."""
import functools
import ftplib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor

BASE = Path(os.environ.get('KARAOKE_DRIVE_ROOT', '/content/drive/MyDrive/VoxNova-Karaoke'))
PROJECT = Path('/content/karaoke-maker')
sys.path.insert(0, str(PROJECT / 'tools'))
from cloud_ftp_workspace import environment
import ftp_cloud_batch as batch


def select_entries(remote, folder):
    rows = remote.list(folder)
    directories = [(n, f) for n, f in rows if f.get('type') == 'dir'
                   and n.lower() not in ('karaoke', '.karaoke-status')]
    normalized = [(n, f) for n, f in directories
                  if 'normali' in n.lower() and 'mp4' not in n.lower()]
    children = normalized or directories
    found = []
    for name, _ in children:
        try:
            found.extend(select_entries(remote, folder.rstrip('/') + '/' + name))
        except ftplib.error_perm:
            continue
    # Prefer normalization only when it actually contains MP3 files.
    if normalized and found:
        return found
    if normalized:
        for name, _ in directories:
            if (name, _) not in normalized:
                found.extend(select_entries(remote, folder.rstrip('/') + '/' + name))
    for name, facts in rows:
        if facts.get('type') == 'file' and name.lower().endswith('.mp3'):
            found.append((folder.rstrip('/') + '/' + name,
                          {'size': int(facts['size']), 'modify': facts.get('modify', '')}))
    return found


def save(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


def main():
    os.environ.update(environment())
    compute = os.environ.get('KARAOKE_COMPUTE', 'cuda')
    os.environ.update(KARAOKE_DEVICE=compute, CUDA_VISIBLE_DEVICES='0' if compute == 'cuda' else '')
    import torch
    if compute == 'cuda':
        assert torch.cuda.is_available(), 'CUDA required'
    ftplib.FTP = functools.partial(ftplib.FTP, encoding='latin-1')
    config = json.loads((BASE / 'gpu-ftp-batch.json').read_text())
    config.update(workers=5 if compute == 'cuda' else 1, require_gpu=compute == 'cuda', limit=0)
    remote = batch.Remote(config)
    state_path = BASE / 'mp3-resume-record.json'
    state = json.loads(state_path.read_text()) if state_path.exists() else {'songs': {}}
    songs = state['songs']
    roots = [n for n, f in remote.list('/') if f.get('type') == 'dir'
             and 'karaoke' not in n.lower() and 'background' not in n.lower()]
    roots.sort(key=lambda n: (not any(k in n.lower() for k in ('danish', 'denmark', 'lh mp3')), n))
    selected = []
    for root in roots:
        try:
            selected.extend(select_entries(remote, '/' + root))
        except (ftplib.Error, OSError) as exc:
            print('[DISCOVERY ERROR]', root, str(exc), flush=True)
        if len(selected) >= 120:
            break
    selected = list(dict((source, fp) for source, fp in selected).items())
    save(BASE / 'mp3-selected-manifest.json', selected)
    print('[QUEUE SELECTED]', len(selected), flush=True)
    guard = threading.RLock()
    original_upload = remote.upload

    def upload(local, destination):
        original_upload(local, destination)
        if destination.endswith('.json') and '/.karaoke-status/' in destination:
            receipt = json.loads(Path(local).read_text())
            with guard:
                songs[receipt['source']] = dict(status='completed', receipt=receipt)
                save(state_path, state)
    remote.upload = upload
    def failure(source,detail):
        with guard:
            songs.setdefault(source,{})['failure']=detail
            save(state_path,state)
    def one(item):
        source, fingerprint = item
        with guard:
            songs.setdefault(source, {})['status'] = 'running'
            songs[source]['updated'] = time.time()
            save(state_path, state)
        cfg = dict(config, input_folder=str(PurePosixPath(source).parent),failure_callback=failure)
        rc = batch._run_items(cfg, remote, [(source, fingerprint)])
        with guard:
            songs[source]['status'] = 'completed' if rc == 0 else 'failed_retry_next_run'
            save(state_path, state)
            complete = sum(v.get('status') == 'completed' for v in songs.values())
            print('[QUEUE PROGRESS]', complete, 'completed/verified', flush=True)
    print('[WORKERS]', config['workers'], 'compute:', compute, flush=True)
    with ThreadPoolExecutor(max_workers=config['workers']) as pool:
        list(pool.map(one, selected[:120]))



if __name__ == '__main__':
    main()
