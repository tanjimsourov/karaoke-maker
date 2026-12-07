"""Launch one 	ools/workflow.py run subprocess per folder for parallel folder processing."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', default=str(ROOT / 'config' / 'ftp-gpu.h100.json'))
    p.add_argument('--folders', nargs='*', default=None,
                   help='Folders to process (default: config["source"])')
    p.add_argument('--concurrency', type=int, default=None,
                   help='Max subprocesses in flight (default: number of folders)')
    a = p.parse_args()

    with open(a.config, encoding='utf-8') as fh:
        cfg = json.load(fh)

    folders = list(a.folders) if a.folders else [cfg.get('source', '')]
    folders = [f for f in folders if f]
    if not folders:
        print('[PARALLEL] No folders to process', flush=True)
        return 0

    n = a.concurrency or len(folders)
    procs = []
    for folder in folders:
        cmd = [sys.executable, '-m', 'tools.workflow', 'run',
               '--config', a.config,
               '--job-folder', folder]
        env = dict(os.environ)
        env['KARAOKE_CONFIG'] = a.config
        print('[PARALLEL] spawning %s' % ' '.join(cmd), flush=True)
        procs.append(subprocess.Popen(cmd, cwd=str(ROOT), env=env))

    rc = 0
    for proc in procs:
        rc |= proc.wait()
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
