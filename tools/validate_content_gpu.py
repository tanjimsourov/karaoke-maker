"""Run a real, bounded GPU content-checker pilot in an installed cloud environment.

Does not provision hardware, change accounts, modify sources or certify ML accuracy.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'config/library-analysis.json')
    parser.add_argument('--limit', type=int, default=3)
    parser.add_argument('--report-dir', type=Path, required=True)
    parser.add_argument('--skip-download', action='store_true')
    parser.add_argument('--stage-timeout', type=int, default=7200)
    args = parser.parse_args()
    if args.limit < 1 or args.stage_timeout < 1:
        parser.error('limit and stage-timeout must be positive')
    cfg_path = args.config.resolve()
    cfg = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
    source = (cfg_path.parent / cfg['source_folder']).resolve()
    report_dir = args.report_dir.resolve()
    if report_dir == source or source in report_dir.parents:
        parser.error('report-dir must be outside the source folder')
    extensions = {ext.lower() for ext in cfg['extensions']}
    candidates = source.rglob('*') if cfg.get('recursive', True) else source.glob('*')
    if not source.is_dir() or not any(p.is_file() and p.suffix.lower() in extensions for p in candidates):
        parser.error('source folder contains no supported test media')
    report_dir.mkdir(parents=True, exist_ok=True)
    result_path = report_dir / 'gpu-validation.json'
    result = {'started_at': datetime.now(timezone.utc).isoformat(),
              'scope': 'content checker only; not karaoke rendering or ML accuracy certification',
              'config': str(cfg_path), 'steps': [], 'passed': False}

    def save():
        temporary = result_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(result, indent=2), encoding='utf-8')
        temporary.replace(result_path)

    def run(name, command):
        print(f'[START] {name}', flush=True)
        start = time.monotonic()
        step = {'name': name, 'status': 'running'}
        result['steps'].append(step)
        save()
        try:
            completed = subprocess.run(command, cwd=ROOT, check=False, timeout=args.stage_timeout)
            step['exit_code'] = completed.returncode
            if completed.returncode:
                raise RuntimeError(f'{name} exited with {completed.returncode}')
            step['status'] = 'passed'
        except BaseException:
            step['status'] = 'failed_or_interrupted'
            raise
        finally:
            step['seconds'] = round(time.monotonic() - start, 2)
            save()
        print(f'[DONE] {name} ({step["seconds"]}s)', flush=True)

    try:
        # Match the existing Qwen adapter's requirements before large downloads.
        run('gpu', [sys.executable, '-u', '-c',
            'import torch; print(torch.__version__); '
            'assert torch.cuda.is_available(), "CUDA unavailable"; '
            'print(torch.cuda.get_device_name(0)); '
            'assert torch.cuda.is_bf16_supported(), "Current Qwen backend requires BF16"'])
        prefix = [sys.executable, '-u', str(ROOT / 'tools/analyze_library.py')]
        if not args.skip_download:
            run('prepare_models', prefix + ['prepare', '--config', str(cfg_path)])
        run('load_models', prefix + ['run', '--config', str(cfg_path), '--check'])
        run('pilot', prefix + ['run', '--config', str(cfg_path), '--limit', str(args.limit), '--retry-errors'])
        result['passed'] = True
        result['note'] = 'Inspect the exported catalog for actual processed records; cached stages may be reused.'
    except (Exception, KeyboardInterrupt) as exc:
        result['error'] = str(exc) or 'Interrupted'
        print(f'[FAILED] {result["error"]}', flush=True)
    finally:
        result['finished_at'] = datetime.now(timezone.utc).isoformat()
        save()
    print(f'[REPORT] {result_path}', flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
