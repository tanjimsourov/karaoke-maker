"""Run resumable library screening independently of karaoke rendering."""
import os
from pathlib import Path
import subprocess
import sys
ROOT = Path(__file__).resolve().parents[1]
def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    action = args.pop(0) if args and args[0] in {'run','prepare','multi-gpu','rank'} else 'run'
    scripts = {'run':'batch.py','prepare':'prepare_models.py','multi-gpu':'gpu_dispatch.py','rank':'rank_hitlist.py'}
    if action != 'rank' and '--config' not in args:
        args += ['--config', os.environ.get('LIBRARY_ANALYSIS_CONFIG', str(ROOT/'config/library-analysis.json'))]
    return subprocess.call([sys.executable, str(ROOT/'tools/library_analysis'/scripts[action]), *args])
if __name__ == '__main__':
    raise SystemExit(main())
