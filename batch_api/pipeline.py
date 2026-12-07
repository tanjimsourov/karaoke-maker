"""Local media conversion adapter. This module never imports FTP or cloud storage."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


class NeedsReview(RuntimeError):
    """Existing workflow refused automatic delivery pending a human decision."""


def sha256(path: Path) -> str:
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def validate_mp4(path: Path) -> None:
    """Require audio and video streams and a complete, error-free decode."""
    if not path.is_file() or not 0 < path.stat().st_size <= 99_999_999:
        raise ValueError('Missing, empty or oversized MP4 (100 MB delivery limit)')
    ffmpeg = os.environ.get('KARAOKE_FFMPEG', 'ffmpeg')
    subprocess.run([ffmpeg, '-v', 'error', '-xerror', '-nostdin', '-threads', '1', '-i', str(path),
                    '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'],
                   check=True, capture_output=True, timeout=1800)


def job_spec(source: Path, config: dict, encoder: str) -> dict:
    source_type = config.get('source_type', 'mp4')
    screen = source_type in {'zoom', 'singking'}
    artist, sep, title = source.stem.partition(' - ')
    if not sep or not title.strip() or not artist.strip():
        artist, title = 'Unknown Artist', source.stem
    return {
        'source': str(source.resolve()), 'title': title, 'artist': artist,
        'language': config.get('language', 'auto'),
        'mode': 'zoom' if screen else 'music',
        'background': (str(ROOT/'assets/audio-bg/6.jpeg') if source_type == 'mp3' else 'original'),
        'screen_profile': 'white-magenta' if source_type == 'singking' else 'white-blue',
        'profile': 'optimized',
        'separation': {'model': config.get('model', 'htdemucs'), 'overlap': .25},
        # Retain the documented bounded audio-QC retry. No human sign-off is fabricated.
        'audio_quality': {'threads': config.get('threads', 2), 'alternatives': ['htdemucs_ft']},
        'render': {'canvas': '1920x1080', 'fps': 'source_capped' if source_type != 'mp3' else int(os.environ.get('KARAOKE_MAX_FPS', '24')), 'intro_seconds': 10,
                   'intro_countdown': True, 'preset': (os.environ.get('KARAOKE_CPU_PRESET', 'veryfast') if encoder == 'libx264' else 'veryfast'), 'encoder': encoder,
                   'crf': int(os.environ.get('KARAOKE_CPU_CRF', '20')) if encoder == 'libx264' else 14,
                   'highlight_colour': '#FFA500',
                   'countdown_style': os.environ.get('KARAOKE_COUNTDOWN_STYLE', 'arc'),
                   'countdown_colour': os.environ.get('KARAOKE_COUNTDOWN_COLOUR', '#BB3794')},
    }


def _gpu_slots(setting: str, gpu: str, default: int = 1) -> str:
    """Read a per-GPU slot map; reject typos rather than oversubscribe silently."""
    raw = os.environ.get(setting, '')
    if not raw:
        return str(default)
    counts = {}
    for item in raw.split(','):
        device, separator, count = item.strip().partition(':')
        if not separator or not device or device in counts or not count.isdigit() or not 1 <= int(count) <= 6:
            raise ValueError(f'Invalid {setting}: expected GPU:slots with slots in 1..6')
        counts[device] = count
    if gpu not in counts:
        raise ValueError(f'{setting} missing GPU {gpu}')
    return counts[gpu]


def worker_environment(work: Path, config: dict) -> dict:
    """Isolate each subprocess's paths and physical GPU; never mutate shared os.environ."""
    work = work.resolve()
    threads = str(config.get('threads', 1))
    gpu = str(config['gpu'])
    device_key = hashlib.sha256(gpu.encode()).hexdigest()[:12]
    encoder = _encoder({**os.environ, 'CUDA_VISIBLE_DEVICES': gpu})
    render_threads = os.environ.get('KARAOKE_RENDER_THREADS', threads)
    filter_threads = os.environ.get('KARAOKE_RENDER_FILTER_THREADS', threads)
    if not filter_threads.isdigit() or not 1 <= int(filter_threads) <= 64:
        raise ValueError('KARAOKE_RENDER_FILTER_THREADS must be 1..64')
    if not render_threads.isdigit() or not 1 <= int(render_threads) <= 64:
        raise ValueError('KARAOKE_RENDER_THREADS must be 1..64')
    for name in ('exports', 'jobs', 'render', 'tmp'):
        (work/name).mkdir(parents=True, exist_ok=True)
    # Screening reports must live inside the job workspace, not the shared
    # reports directory. Preserve the original model/policy configuration and
    # resolve its model paths against the original configuration's directory.
    screening_config = Path(os.environ.get('CONTENT_CHECKER_CONFIG', str(ROOT/'config/content-checker.json'))).resolve()
    screening = json.loads(screening_config.read_text(encoding='utf-8-sig'))
    screening['models_base'] = str((screening_config.parent / screening.get('models_base', '.')).resolve())
    screening['reports'] = str(work/'content-reports')
    job_screening_config = work/'content-checker.json'
    job_screening_config.write_text(json.dumps(screening,ensure_ascii=False,indent=2),encoding='utf-8')
    env = {**os.environ,
           'CONTENT_CHECKER_CONFIG': str(job_screening_config),
           'CONTENT_CHECKER_LOCK_DIR': str(ROOT/'work/content-checker-locks'/device_key),
           'CLOUD_ENCODER': encoder,
           'KARAOKE_OCR_WORKERS': threads,
           'KARAOKE_PROJECT_ROOT': str(ROOT), 'KARAOKE_SKIP_DOTENV': '1',
           'CUDA_DEVICE_ORDER': 'PCI_BUS_ID', 'CUDA_VISIBLE_DEVICES': gpu,
           'KARAOKE_DEVICE': 'cuda', 'KARAOKE_KEEP_MODELS': '0',
           'KARAOKE_OUTPUT_DIR': str(work/'exports'),
           'KARAOKE_WORK_DIR': str(work/'jobs'),
           'KARAOKE_RENDER_WORK_DIR': str(work/'render'),
           'TMPDIR': str(work/'tmp'), 'TMP': str(work/'tmp'), 'TEMP': str(work/'tmp'),
           'KARAOKE_EXTRA_INPUT_DIRS': '[]', 'KARAOKE_CLEANUP_AFTER_SONG': '0',
           'KARAOKE_SERVER_CONCURRENT': '1',
           'KARAOKE_CLOUD_GPU_SLOTS': _gpu_slots('BATCH_GPU_STAGE_SLOTS', gpu),
           'KARAOKE_CLOUD_GPU_POOL': 'gpu-' + device_key,
           'KARAOKE_GUARD_GPU_RENDER': '1' if encoder == 'h264_nvenc' else '0',
           'KARAOKE_FFMPEG_THREADS': render_threads, 'KARAOKE_FFMPEG_FILTER_THREADS': filter_threads,
           'OMP_NUM_THREADS': threads, 'MKL_NUM_THREADS': threads,
           'OPENBLAS_NUM_THREADS': threads, 'NUMEXPR_NUM_THREADS': threads,
           'CONTENT_FLAG_ACTION': os.environ.get('CONTENT_FLAG_ACTION', 'blur'),
           'CONTENT_BLUR_FALLBACK': os.environ.get('CONTENT_BLUR_FALLBACK', 'neutral'),
           'KARAOKE_VIDEO_ACCEL': os.environ.get('KARAOKE_VIDEO_ACCEL', 'auto')}
    if encoder == 'libx264':
        cpu_slots = os.environ.get('BATCH_CPU_RENDER_SLOTS', '1')
        if not cpu_slots.isdigit() or not 1 <= int(cpu_slots) <= 6:
            raise ValueError('BATCH_CPU_RENDER_SLOTS must be 1..6')
        env['KARAOKE_CLOUD_RENDER_SLOTS'] = cpu_slots
        env['KARAOKE_CLOUD_RENDER_POOL'] = 'cpu-render'
    elif os.environ.get('BATCH_GPU_RENDER_SLOTS'):
        env['KARAOKE_CLOUD_RENDER_SLOTS'] = _gpu_slots('BATCH_GPU_RENDER_SLOTS', gpu)
        env['KARAOKE_CLOUD_RENDER_POOL'] = 'render-' + device_key
    # Screening is mandatory for the new video API. Do not inherit an old bypass.
    env.pop('CONTENT_CHECKER_DISABLED', None)
    return env


def _encoder(env: dict) -> str:
    requested = env.get('CLOUD_ENCODER', 'h264_nvenc')
    if requested not in {'h264_nvenc', 'auto', 'libx264'}:
        raise ValueError('CLOUD_ENCODER must be auto, h264_nvenc or libx264')
    return select_encoder(env) if requested == 'auto' else requested


def probe_encoder(encoder: str, env: dict) -> None:
    """Prove the encoder actually encodes a stream; encoder listing is not enough."""
    env = {**os.environ, **env}
    if encoder not in {'h264_nvenc', 'libx264'}:
        raise ValueError('Unsupported encoder')
    options = ['-gpu', '0'] if encoder == 'h264_nvenc' else ['-preset', env.get('KARAOKE_CPU_PRESET', 'veryfast'), '-threads:v', '2']
    command = [env.get('KARAOKE_FFMPEG', 'ffmpeg'), '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
               'testsrc2=size=1920x1080:rate=24', '-t', '0.2', '-c:v', encoder, *options,
               '-pix_fmt', 'yuv420p', '-f', 'null', '-']
    try:
        probe = subprocess.run(command, env=env, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f'{encoder} startup probe could not run') from exc
    if probe.returncode != 0:
        reason = probe.stderr.decode(errors='replace')[-1000:] if isinstance(probe.stderr, bytes) else str(probe.stderr)[-1000:]
        label = 'NVENC' if encoder == 'h264_nvenc' else 'libx264'
        raise RuntimeError(f'{label} unavailable on GPU {env.get("CUDA_VISIBLE_DEVICES", "?")}: {reason}')


def require_nvenc(env: dict) -> None:
    """An explicit NVENC requirement must never silently fall back."""
    probe_encoder('h264_nvenc', env)
    print('[NVENC OK] GPU '+env.get('CUDA_VISIBLE_DEVICES','?'), flush=True)


def select_encoder(env: dict) -> str:
    """Auto mode prefers working NVENC, otherwise verifies CPU H.264 encoding."""
    requested = env.get('CLOUD_ENCODER', 'h264_nvenc')
    if requested not in {'h264_nvenc', 'libx264', 'auto'}:
        raise ValueError('CLOUD_ENCODER must be auto, h264_nvenc or libx264')
    if requested != 'auto':
        probe_encoder(requested, env)
        return requested
    try:
        probe_encoder('h264_nvenc', env)
        return 'h264_nvenc'
    except RuntimeError as exc:
        print('[ENCODER] '+str(exc)+'; testing CPU fallback.', file=sys.stderr, flush=True)
        probe_encoder('libx264', env)
        return 'libx264'


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == 'posix':
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if os.name == 'posix':
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            process.kill()
        process.wait()


def convert(source: Path, work: Path, config: dict) -> Path:
    """Call the existing converter, preserving draft review artifacts and logs."""
    work = work.resolve()
    env = worker_environment(work, config)
    spec = work/'job.json'
    job = job_spec(source, config, _encoder(env))
    if spec.exists() and json.loads(spec.read_text(encoding='utf-8')) != job:
        raise ValueError('Processing settings changed for a recovered job; preserve its workspace and resubmit')
    spec.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding='utf-8')
    python = Path(os.environ.get('BATCH_WORKFLOW_PYTHON', sys.executable))
    command = [str(python), '-u', str(ROOT/'karaoke.py'), 'run', '--job', str(spec),
               '--automatic-export', '--resilient-export', '--verify-output', '--keep-work', '--parallel-stages']
    timeout = int(os.environ.get('BATCH_JOB_TIMEOUT_SECONDS', '14400'))
    deadline = time.monotonic() + timeout
    stop = config.get('stop')
    with (work/'conversion.log').open('ab') as log:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=(os.name == 'posix'))
        try:
            while process.poll() is None:
                if stop is not None and stop.is_set():
                    raise InterruptedError('Worker shutdown; job will resume')
                if time.monotonic() >= deadline:
                    raise TimeoutError('Conversion exceeded job timeout')
                time.sleep(.5)
        finally:
            _terminate(process)
    if process.returncode == 2:
        raise NeedsReview('Existing pipeline requires review; inspect conversion.log and generated review evidence')
    if process.returncode != 0:
        raise RuntimeError(f'Converter exited {process.returncode}; see conversion.log')
    files = sorted((work/'exports').glob('*_Karaoke.mp4'))
    if len(files) != 1:
        raise RuntimeError(f'Expected exactly one automatically exported MP4, found {len(files)}')
    return files[0]


def evidence(work: Path) -> dict:
    """Collect stage durations and the existing review-report summary (not an approval)."""
    metrics, warnings = [], []
    for pattern, destination in (('**/stage-metrics.jsonl',metrics),('**/skipped-stages.jsonl',warnings)):
        for path in sorted(work.glob(pattern)):
            try:
                for line in path.read_text(encoding='utf-8').splitlines():
                    try: destination.append(json.loads(line))
                    except ValueError: continue
            except OSError as exc:
                warnings.append({'stage':'evidence_collection','error':str(exc),'action':'continued_with_warning'})
    reports = sorted(work.glob('**/delivery-verification.json'))
    review = None
    if len(reports) == 1:
        try:
            report = json.loads(reports[0].read_text(encoding='utf-8'))
            if not isinstance(report,dict):raise ValueError('Report is not an object')
            review = {'status':report.get('status'),'issues':report.get('issues',[]),'limitations':report.get('limitations',[])}
        except (OSError,ValueError) as exc:
            warnings.append({'stage':'delivery_verification','error':str(exc),'action':'continued_with_warning'})
    encoder = os.environ.get('CLOUD_ENCODER', 'h264_nvenc')
    try:
        if (work/'job.json').is_file():
            encoder = json.loads((work/'job.json').read_text(encoding='utf-8'))['render']['encoder']
    except (OSError, ValueError, KeyError, TypeError):
        warnings.append({'stage':'evidence_collection','error':'Encoder metadata unavailable'})
    return {'stage_metrics': metrics, 'delivery_review': review, 'review_required': False,
            'approval':'automatic_unreviewed','warnings':warnings,'requested_video_encoder':encoder}
