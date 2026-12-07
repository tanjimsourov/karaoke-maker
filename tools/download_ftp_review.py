"""Download recent completed FTP karaoke MP4s for local review."""
import argparse
import json
import os
from pathlib import Path
import sys
import random

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ftp_cloud_batch import Remote


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--secret', type=Path, required=True)
    parser.add_argument('--folder', default='/Danish New/karaoke')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--count', type=int, default=3)
    parser.add_argument('--receipts', type=Path)
    args = parser.parse_args()
    if not 1 <= args.count <= 5:
        parser.error('--count must be 1 to 5')
    secret = json.loads(args.secret.read_text(encoding='utf-8'))
    os.environ['KARAOKE_FTP_USER'] = secret['user']
    os.environ['KARAOKE_FTP_PASSWORD'] = secret['password']
    remote = Remote({'host': secret['host'], 'port': secret.get('port', 21), 'tls': secret.get('tls', False)})
    if args.receipts:
        receipts = json.loads(args.receipts.read_text(encoding='utf-8'))
        options = [row for row in receipts if row.get('output', '').startswith(args.folder.rstrip('/') + '/')]
        random.Random(20261204).shuffle(options)
        rows = [(Path(row['output']).name, remote.facts(row['output'])) for row in options[:args.count]]
    else:
        rows = [(name, facts) for name, facts in remote.list(args.folder)
                if facts.get('type') == 'file' and name.lower().endswith('.mp4')
                and 'draft' not in name.lower()]
        rows.sort(key=lambda row: row[1].get('modify', ''), reverse=True)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, facts in rows[:args.count]:
        target = args.output / name
        size = int(facts['size'])
        if not target.is_file() or target.stat().st_size != size:
            remote.download(args.folder.rstrip('/') + '/' + name, target, size)
        print(json.dumps({'path': str(target), 'bytes': target.stat().st_size,
                          'ftp_modified': facts.get('modify', '')}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
