"""Sampled visual content screening. No automatic safety certification."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / 'config/content-checker.json'


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                     delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        temporary = f.name
    os.replace(temporary, path)


def config(path):
    path = Path(path).resolve()
    cfg = json.loads(path.read_text(encoding='utf-8-sig'))
    if cfg.get('policy') not in ('block_flags', 'review_all'):
        raise ValueError('policy must be block_flags or review_all')
    base = (path.parent / cfg.get('models_base', '.')).resolve()
    for group, key in [('nudenet', 'model_path'), ('violence', 'model_dir')]:
        cfg['visual'][group][key] = str((base / cfg['visual'][group][key]).resolve())
    cfg['reports'] = str((path.parent / cfg['reports']).resolve())
    return cfg


def identity(cfg):
    # Bind cached decisions to exact weights, policy, sampling and implementation.
    models = []
    for group, key in [('nudenet', 'model_path'), ('violence', 'model_dir')]:
        if not cfg['visual'][group].get('enabled', True):
            continue
        p = Path(cfg['visual'][group][key])
        if not p.exists():
            raise FileNotFoundError(f'Missing {group} model: {p}; run prepare first')
        files = [p] if p.is_file() else sorted(p.rglob('*'))
        models.extend((str(f), sha(f)) for f in files if f.is_file() and '.cache' not in f.parts)
    payload = [cfg, models, sha(__file__), sha(ROOT/'tools/content_checker/visual.py')]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def allowed(report, policy):
    if report.get('review') == 'rejected':
        return False
    if report.get('status') != 'complete':
        return False
    if report.get('review') == 'approved':
        return True
    return policy == 'block_flags' and report.get('review_status') == 'UNVERIFIED_NO_FLAG'


def screen(source, cfg, signature, analyzer=None):
    source = Path(source).resolve()
    source_hash = sha(source)
    key = hashlib.sha256((source_hash + signature).encode()).hexdigest()
    destination = Path(cfg['reports']) / (key + '.json')
    if destination.exists():
        report = json.loads(destination.read_text(encoding='utf-8'))
        if (report.get('status') == 'complete' and report.get('source_sha256') == source_hash
                and report.get('signature') == signature):
            print(f'[CACHED] {source.name}', flush=True)
            return report
    try:
        result = subprocess.run([cfg.get('ffprobe', 'ffprobe'), '-v', 'error',
            '-show_streams', '-show_format', '-of', 'json', str(source)],
            capture_output=True, text=True, check=True, timeout=60)
        probe = json.loads(result.stdout)
        if not any(s.get('codec_type') == 'video' for s in probe['streams']):
            raise ValueError('No video stream; audio/lyric abuse screening is not implemented')
        duration = float(probe['format']['duration'])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('Invalid duration')
        if callable(analyzer):
            analyzer = analyzer()
        if analyzer is None:
            from content_checker.visual import VisualAnalyzer
            analyzer = VisualAnalyzer(cfg)
        print(f'[SCREEN] {source.name} ({duration:.1f}s)', flush=True)
        report = analyzer.analyse(source, duration)
        if sha(source) != source_hash:
            raise ValueError('Source changed while screening')
    except Exception as exc:
        report = {'status': 'error', 'review_status': 'ORANGE_REVIEW', 'error': str(exc)}
    report.update(source=str(source), source_sha256=source_hash, signature=signature,
                  checked_at=datetime.now(timezone.utc).isoformat(), report_file=str(destination))
    write(destination, report)
    return report


def export_reports(reports, folder):
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    book = Workbook(); sheet = book.active; sheet.title = 'Content review'
    rows = [['Source', 'Status', 'Review', 'Category', 'Seconds', 'Pass', 'Error']]
    for r in reports:
        for hit in r.get('findings') or [{}]:
            rows.append([r['source'], r['status'], r.get('review', r.get('review_status')),
                hit.get('category', ''), hit.get('timestamp_s', ''), hit.get('pass', ''), r.get('error', '')])
    with (folder/'content-review.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        for row in rows:
            safe = [('\''+v if isinstance(v, str) and v.startswith(('=', '+', '-', '@')) else v) for v in row]
            writer.writerow(safe); sheet.append(safe)
    for row in sheet.iter_rows(min_row=2):
        colour = 'F6C4C4' if row[2].value == 'rejected' else ('DCF0DC' if row[2].value == 'approved' else 'FFE2A6')
        for cell in row: cell.fill = PatternFill('solid', fgColor=colour)
    sheet.freeze_panes = 'A2'; sheet.auto_filter.ref = sheet.dimensions
    book.save(folder/'content-review.xlsx')


def prepare(cfg):
    import importlib.util
    import shutil
    from huggingface_hub import snapshot_download
    nude = cfg['visual']['nudenet']; violence = cfg['visual']['violence']
    if nude.get('enabled', True):
        spec = importlib.util.find_spec('nudenet')
        if spec is None: raise RuntimeError('Install nudenet==3.4.2 first')
        target = Path(nude['model_path']); target.parent.mkdir(parents=True, exist_ok=True)
        bundled = Path(spec.origin).parent/'320n.onnx'
        if bundled.resolve() != target.resolve(): shutil.copy2(bundled, target)
    if violence.get('enabled', True):
        if violence.get('backend') != 'transformers_qwen':
            raise ValueError('Prepare the exported OpenVINO model separately for CPU backend')
        revision = violence.get('model_revision')
        if not revision or revision in ('main', 'unknown'):
            raise ValueError('Set an immutable model_revision before preparing models')
        snapshot_download('Qwen/Qwen2.5-VL-7B-Instruct', revision=revision,
                          local_dir=violence['model_dir'])
    write(Path(cfg['reports'])/'model-manifest.json', {'signature': identity(cfg)})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['scan', 'prepare', 'review'])
    p.add_argument('--source', type=Path)
    p.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    p.add_argument('--report', type=Path)
    p.add_argument('--result-file', type=Path, help='Atomic machine-readable scan results')
    p.add_argument('--decision', choices=['approved', 'rejected'])
    p.add_argument('--reviewer'); p.add_argument('--note', default='')
    args = p.parse_args(); cfg = config(args.config)
    if args.action == 'prepare': prepare(cfg); return 0
    signature = identity(cfg)
    if args.action == 'review':
        if not args.report or not args.decision or not args.reviewer: p.error('Review requires report, decision and reviewer')
        r = json.loads(args.report.read_text(encoding='utf-8'))
        if r['signature'] != signature or sha(r['source']) != r['source_sha256']:
            raise ValueError('Stale report; rescan first')
        if r['status'] != 'complete': raise ValueError('Technical errors must be resolved before review')
        r.update(review=args.decision, reviewer=args.reviewer, review_note=args.note,
                 reviewed_at=datetime.now(timezone.utc).isoformat())
        write(args.report, r); return 0
    if not args.source or not args.source.exists(): p.error('Existing --source file/folder required')
    from content_checker.visual import VisualAnalyzer
    holder = []
    def analyzer():
        if not holder:
            holder.append(VisualAnalyzer(cfg))
        return holder[0]
    files = [args.source] if args.source.is_file() else sorted(
        f for f in args.source.rglob('*') if f.suffix.lower() in {'.mp4', '.mkv', '.mov', '.avi', '.webm', '.m4v'})
    reports = []
    for f in files:
        r = screen(f, cfg, signature, analyzer); reports.append(r)
        print(f"[DONE] {f.name}: {r['status']} / {r.get('review_status')}", flush=True)
    import uuid
    export_reports(reports, Path(cfg['reports']) / 'exports' / uuid.uuid4().hex)
    if args.result_file:
        write(args.result_file, {'reports': reports})
    return 0 if reports and all(allowed(r, cfg['policy']) for r in reports) else 2


if __name__ == '__main__':
    try: sys.exit(main())
    except Exception as exc: print(f'[CONTENT CHECK FAILED] {exc}', file=sys.stderr); sys.exit(1)
