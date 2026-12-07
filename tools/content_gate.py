"""Fail-closed screening boundary shared by conversion entry points."""
import os
from pathlib import Path
import subprocess
import sys
import time
import json
import tempfile
from contextlib import contextmanager, nullcontext

class ContentReviewRequired(RuntimeError):
    """Completed scan cannot be safely remediated under the policy."""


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
    lock_folder = os.environ.get('CONTENT_CHECKER_LOCK_DIR', str(root / 'tmp/content-checker-locks'))
    server = os.environ.get('KARAOKE_SERVER_CONCURRENT') == '1'
    cuda = os.environ.get('KARAOKE_DEVICE') == 'cuda'
    slots = os.environ.get('KARAOKE_CLOUD_GPU_SLOTS')

    @contextmanager
    def gpu_slot(*, screening=False):
        # Use the same GPU pool as separation, alignment and ASR. The batch
        # worker's report and remediation files are isolated per job.
        gate = nullcontext()
        if server and cuda and slots:
            from model_queue import resource_slots
            gate = resource_slots(os.environ.get('KARAOKE_CLOUD_GPU_POOL','cloud-gpu-stage'), slots=int(slots))
        with gate:
            threshold = os.environ.get('KARAOKE_GPU_SCREEN_MIN_FREE_MIB') if screening else None
            if cuda and (threshold or (server and slots)):
                from stage_metrics import gpu_memory_admission
                if threshold:
                    gpu_memory_admission(min_free_mib=int(threshold))
                else:
                    gpu_memory_admission()
            yield

    def cpu_render_slot():
        # Blur/neutral encoding shares the CPU renderer budget with final
        # karaoke exports. Waiting for it must not reserve an AI slot.
        render_slots = os.environ.get('KARAOKE_CLOUD_RENDER_SLOTS')
        if server and os.environ.get('CLOUD_ENCODER') == 'libx264' and render_slots:
            from model_queue import resource_slots
            return resource_slots(os.environ.get('KARAOKE_CLOUD_RENDER_POOL','cpu-render'), slots=int(render_slots))
        return nullcontext()

    def scan(args, **kwargs):
        # Do not hold an AI slot while queued for the exclusive scanner.
        # Release both locks after each scan so another song may screen
        # while this one is being blurred on CPU. Local non-server callers
        # retain the whole-job lock for their potentially shared artifacts.
        with (screening_slot(lock_folder, timeout) if server else nullcontext()):
            with gpu_slot(screening=True):
                return subprocess.run(args, timeout=timeout, **kwargs)

    with (nullcontext() if server else screening_slot(lock_folder, timeout)):
        if os.environ.get('CONTENT_FLAG_ACTION', 'block') != 'blur':
            scan(command, check=True)
            return None
        with tempfile.TemporaryDirectory(dir=root/'tmp') as temporary:
            result = Path(temporary)/'scan.json'
            completed = scan(command+['--result-file',str(result)])
            if completed.returncode not in (0,2) or not result.is_file():
                raise RuntimeError('Content checker failed; refusing rendering')
            reports=json.loads(result.read_text(encoding='utf8'))['reports']
            if len(reports)!=1 or reports[0].get('status')!='complete':
                raise RuntimeError('Incomplete content screening; refusing rendering')
            report=reports[0]
            if report.get('review')=='rejected':
                raise ContentReviewRequired('Reviewer rejected source; refusing rendering')
            if not report.get('findings'):
                if completed.returncode:raise ContentReviewRequired('Content policy requires review')
                return None
            from content_blur import create
            # Every retry starts from the original pixels and strengthens all
            # intervals found so far, avoiding successive lossy encodes.
            blur_report=dict(report)
            findings=list(report['findings'])
            for radius in (40,96):
                blur_report={**blur_report,'findings':list(findings)}
                # GPU encoding (if available) still needs a GPU slot. The
                # RTX 3090 CPU fallback should leave AI slots available.
                try:
                    with (gpu_slot() if server and os.environ.get('CLOUD_ENCODER')=='h264_nvenc' else cpu_render_slot()):
                        cleaned=create(source,blur_report,radius=radius)
                except (OSError, subprocess.SubprocessError) as exc:
                    if os.environ.get('CONTENT_BLUR_FALLBACK', 'block') != 'neutral':
                        raise
                    print(f'[CONTENT] Blur rendering unavailable; replacing background: {exc}', flush=True)
                    break
                verification=command.copy()
                verification[verification.index('--source')+1]=str(cleaned)
                # A successful exit without a new report must not reuse the
                # preceding source/retry scan and trigger another render.
                result.unlink(missing_ok=True)
                verified=scan(verification+['--result-file',str(result)])
                if verified.returncode not in (0,2) or not result.is_file():
                    raise RuntimeError('Blur verification failed; refusing rendering')
                reports=json.loads(result.read_text(encoding='utf8'))['reports']
                if len(reports)!=1 or reports[0].get('status')!='complete' or reports[0].get('review')=='rejected':
                    raise RuntimeError('Incomplete/rejected blur verification; refusing rendering')
                report=reports[0]
                if verified.returncode==0 and not report.get('findings'):return cleaned
                if not report.get('findings'):raise ContentReviewRequired('Content policy requires review')
                findings.extend(report['findings'])
            if os.environ.get('CONTENT_BLUR_FALLBACK', 'block') != 'neutral':
                raise ContentReviewRequired('Flagged scenes remain after two blur passes; refusing rendering')
            # Persistent detections: discard all original video pixels rather
            # than deliver an inadequately blurred background. The workflow
            # retains the untouched source for audio and lyric timing.
            from content_blur import create_neutral
            print('[CONTENT] Persistent flags; generating neutral background for verification.', flush=True)
            with cpu_render_slot():
                cleaned = create_neutral(source, blur_report)
            verification = command.copy()
            verification[verification.index('--source')+1] = str(cleaned)
            result.unlink(missing_ok=True)
            verified = scan(verification+['--result-file',str(result)])
            if verified.returncode not in (0,2) or not result.is_file():
                raise RuntimeError('Neutral background verification failed; refusing rendering')
            reports = json.loads(result.read_text(encoding='utf8'))['reports']
            if len(reports)!=1 or reports[0].get('status')!='complete' or reports[0].get('review')=='rejected':
                raise RuntimeError('Incomplete/rejected neutral verification; refusing rendering')
            if verified.returncode!=0 or reports[0].get('findings'):
                raise ContentReviewRequired('Neutral background did not pass content policy; refusing rendering')
            print('[CONTENT] Neutral background passed screening; continuing conversion.', flush=True)
            return cleaned
