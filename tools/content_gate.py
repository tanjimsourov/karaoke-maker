"""Fail-closed screening boundary shared by conversion entry points."""
import os
from pathlib import Path
import subprocess
import sys
import time
import json
import tempfile
from contextlib import contextmanager

VIDEO_EXTENSIONS = {'.mp4', '.mkv', '.mov', '.avi', '.webm', '.m4v'}

@contextmanager
def screening_slot(folder, timeout):
    from library_analysis.batch import single_worker
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    while True:
        lock = single_worker(folder / 'screening.lock')
        try:
            lock.__enter__()
            break
        except RuntimeError:
            if time.monotonic() - started >= timeout:
                raise TimeoutError('Timed out waiting for content-screening slot')
            time.sleep(1)
    try:
        yield
    finally:
        lock.__exit__(None, None, None)

def require_content_screen(source):
    source = Path(source).resolve()
    if source.suffix.lower() not in VIDEO_EXTENSIONS:
        return
    if os.environ.get('CONTENT_CHECKER_DISABLED', '').strip() in ('1', 'true', 'yes'):
        print('[CONTENT] Disabled by CONTENT_CHECKER_DISABLED; skipping screening.', flush=True)
        return None
    root = Path(__file__).resolve().parents[1]
    timeout = float(os.environ.get('CONTENT_CHECKER_TIMEOUT_SECONDS', '7200'))
    if timeout <= 0:
        raise ValueError('CONTENT_CHECKER_TIMEOUT_SECONDS must be positive')
    command = [os.environ.get('CONTENT_CHECKER_PYTHON', sys.executable),
               str(root / 'tools/check_content.py'), 'scan', '--source', str(source)]
    if os.environ.get('CONTENT_CHECKER_CONFIG'):
        command += ['--config', os.environ['CONTENT_CHECKER_CONFIG']]
    with screening_slot(os.environ.get('CONTENT_CHECKER_LOCK_DIR', str(root / 'tmp/content-checker-locks')), timeout):
        if os.environ.get('CONTENT_FLAG_ACTION', 'block') != 'blur':
            subprocess.run(command, check=True, timeout=timeout)
            return None
        with tempfile.TemporaryDirectory(dir=root/'tmp') as temporary:
            result = Path(temporary)/'scan.json'
            completed = subprocess.run(command+['--result-file',str(result)], timeout=timeout)
            if completed.returncode not in (0,2) or not result.is_file():
                raise RuntimeError('Content checker failed; refusing rendering')
            reports=json.loads(result.read_text(encoding='utf8'))['reports']
            if len(reports)!=1 or reports[0].get('status')!='complete':
                raise RuntimeError('Incomplete content screening; refusing rendering')
            report=reports[0]
            if report.get('review')=='rejected':
                raise RuntimeError('Reviewer rejected source; refusing rendering')
            if not report.get('findings'):
                if completed.returncode:raise RuntimeError('Content policy requires review')
                return None
            from content_blur import create
            # Every retry starts from the original pixels and strengthens all
            # intervals found so far, avoiding successive lossy encodes.
            blur_report=dict(report)
            findings=list(report['findings'])
            for radius in (40,96):
                blur_report={**blur_report,'findings':list(findings)}
                cleaned=create(source,blur_report,radius=radius)
                verification=command.copy()
                verification[verification.index('--source')+1]=str(cleaned)
                # A successful exit without a new report must not reuse the
                # preceding source/retry scan and trigger another render.
                result.unlink(missing_ok=True)
                verified=subprocess.run(verification+['--result-file',str(result)],timeout=timeout)
                if verified.returncode not in (0,2) or not result.is_file():
                    raise RuntimeError('Blur verification failed; refusing rendering')
                reports=json.loads(result.read_text(encoding='utf8'))['reports']
                if len(reports)!=1 or reports[0].get('status')!='complete' or reports[0].get('review')=='rejected':
                    raise RuntimeError('Incomplete/rejected blur verification; refusing rendering')
                report=reports[0]
                if verified.returncode==0 and not report.get('findings'):return cleaned
                if not report.get('findings'):raise RuntimeError('Content policy requires review')
                findings.extend(report['findings'])
            raise RuntimeError('Flagged scenes remain after two blur passes; refusing rendering')
