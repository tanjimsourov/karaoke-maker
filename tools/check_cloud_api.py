"""Instant local check of a VoxNova cloud API: /health and /metrics job counts."""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_env(path=ROOT / '.env.gpu'):
    values = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            text = line.strip()
            if text and not text.startswith('#') and '=' in text:
                name, value = text.split('=', 1)
                values[name] = value.strip().strip('"').strip("'")
    return values


def get(url, key=None, timeout=10):
    request = urllib.request.Request(url)
    if key:
        request.add_header('X-Admin-Key', key)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read().decode('utf-8', 'replace')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default=os.environ.get('CLOUD_API_URL', 'http://127.0.0.1:8099'))
    parser.add_argument('--admin-key', default=None)
    args = parser.parse_args()
    key = args.admin_key or os.environ.get('CLOUD_ADMIN_SECRET') or read_env().get('CLOUD_ADMIN_SECRET')
    base = args.url.rstrip('/')
    ok = True
    try:
        status, body = get(base + '/health')
        print(f'health      {status} {body.strip()}')
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        print(f'health      UNREACHABLE {base}/health -> {error}')
        sys.exit(2)
    try:
        status, body = get(base + '/metrics', key=key)
        counts = {}
        for line in body.splitlines():
            if line.startswith('karaoke_jobs{'):
                inner = line.split('{', 1)[1].split('}', 1)[0]
                status_name = inner.split('="', 1)[1].split('"', 1)[0]
                counts[status_name] = int(line.rsplit(' ', 1)[1])
            elif line.startswith('karaoke_cleanup_pending '):
                counts['cleanup_pending'] = int(line.rsplit(' ', 1)[1])
            elif line.startswith('karaoke_cleanup_retrying '):
                counts['cleanup_retrying'] = int(line.rsplit(' ', 1)[1])
        print(f'metrics     {status} jobs={json.dumps(counts, sort_keys=True)}')
    except urllib.error.HTTPError as error:
        ok = False
        print(f'metrics     {error.code} (admin key missing/invalid for {base})')
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        ok = False
        print(f'metrics     UNREACHABLE {base}/metrics -> {error}')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
