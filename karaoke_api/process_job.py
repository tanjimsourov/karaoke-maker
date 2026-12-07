"""Background job processor for the karaoke API."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

from project_runtime import ROOT as PR_ROOT, FFMPEG  # noqa: F401
from ftp_cloud_batch import Remote, remote_path, file_sha, content_action  # noqa: F401
from local_karaoke import slugify

API_DIR = Path(__file__).resolve().parent
JOBS_FILE = API_DIR / 'jobs.json'
SPOOL_ROOT = API_DIR / 'spool'

_lock = threading.Lock()


def load_jobs():
    try:
        return json.loads(JOBS_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save_jobs(jobs):
    tmp = JOBS_FILE.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(jobs, indent=2, ensure_ascii=False), encoding='utf-8')
    tmp.replace(JOBS_FILE)


JOBS = load_jobs()


def ftp_config():
    return {
        'host': os.environ['KARAOKE_FTP_HOST'],
        'port': int(os.environ.get('KARAOKE_FTP_PORT', '2157')),
        'tls': os.environ.get('KARAOKE_FTP_TLS', 'false').lower() == 'true',
        'user_env': 'KARAOKE_FTP_USER',
        'password_env': 'KARAOKE_FTP_PASSWORD',
        'encoding': 'auto',
        'transfer_verification': 'sha256',
    }


def convert_song(local_source, config):
    """Run karaoke.py pipeline on one local MP4 source, return output MP4 path."""
    from render_encoder import resolve_encoder
    encoder = resolve_encoder(
        config.get('encoder', os.environ.get('CLOUD_ENCODER', 'libx264')), str(FFMPEG)
    )
    output_dir = Path(config.get('output_dir') or os.environ.get('KARAOKE_OUTPUT_DIR') or local_source.parent / 'exports').resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    artist, separator, title = local_source.stem.partition(' - ')
    if not separator:
        artist, title = 'Unknown Artist', local_source.stem
    job = {
        'source': str(local_source.resolve()),
        'title': title,
        'artist': artist,
        'language': config.get('language', 'da'),
        'mode': 'music',
        'background': 'original',
        'profile': 'optimized',
        'separation': {'model': config.get('model', 'htdemucs'), 'overlap': 0.25},
        'audio_quality': {'threads': int(config.get('threads', 2)), 'alternatives': []},
        'render': {
            'canvas': '1920x1080',
            'fps': config.get('fps', 30),
            'intro_seconds': 10,
            'intro_countdown': True,
            'preset': 'veryfast',
            'encoder': encoder,
            'highlight_colour': config.get('highlight_colour', '#FFA500'),
            'countdown_style': config.get(
                'countdown_style', os.environ.get('KARAOKE_COUNTDOWN_STYLE', 'arc')
            ),
            'countdown_colour': config.get(
                'countdown_colour', os.environ.get('KARAOKE_COUNTDOWN_COLOUR', '#BB3794')
            ),
        },
    }
    spec = local_source.parent / 'job.json'
    spec_tmp = local_source.parent / ('.job.json.%d.tmp' % os.getpid())
    spec_tmp.write_text(json.dumps(job), encoding='utf-8')
    spec_tmp.replace(spec)
    scratch = local_source.parent / 'generated'
    scratch.mkdir(exist_ok=True)
    (scratch / 'tmp').mkdir(exist_ok=True)
    env = {**os.environ,
           'KARAOKE_OUTPUT_DIR': str(output_dir),
           'KARAOKE_WORK_DIR': str(scratch / 'jobs'),
           'KARAOKE_RENDER_WORK_DIR': str(scratch / 'render'),
           'TMPDIR': str(scratch / 'tmp'), 'TMP': str(scratch / 'tmp'), 'TEMP': str(scratch / 'tmp'),
           'KARAOKE_EXTRA_INPUT_DIRS': '[]',
           'KARAOKE_CLEANUP_AFTER_SONG': '0',
           'KARAOKE_SERVER_CONCURRENT': '1',
           'KARAOKE_CLOUD_GPU_SLOTS': str(config.get('gpu_slots', 1)),
           'KARAOKE_FFMPEG_THREADS': str(config.get('render_threads', config.get('threads', 2))),
           'CONTENT_FLAG_ACTION': content_action(config)}
    converter = Path(sys.executable)
    venv_python = PR_ROOT / '.venv-zoom' / 'bin' / 'python'
    if venv_python.is_file() and 'venv-zoom' not in str(converter):
        converter = venv_python
    command = [str(converter), '-u', str(PR_ROOT / 'karaoke.py'), 'run', '--job', str(spec),
               '--automatic-export', '--keep-work', '--parallel-stages']
    subprocess.run(command, cwd=str(PR_ROOT), env=env, check=True)
    files = [f for f in output_dir.glob('*.mp4') if f.is_file()]
    if len(files) != 1:
        raise RuntimeError('Expected exactly one completed MP4 in %s, found %d' % (output_dir, len(files)))
    return files[0]


def process_job(job_id, input_folder, output_folder, source_files):
    """Background worker: download, convert, upload each song."""
    with _lock:
        job = JOBS.get(job_id)
        if not job:
            return
        job['status'] = 'processing'
        job['started_at'] = time.time()
        save_jobs(JOBS)

    config = ftp_config()
    remote = Remote(config)
    total = len(source_files)

    for index, song_name in enumerate(source_files, 1):
        try:
            remote_input = str(PurePosixPath(input_folder) / song_name)
            job_spool = SPOOL_ROOT / job_id / song_name
            if job_spool.exists():
                shutil.rmtree(job_spool)
            job_spool.mkdir(parents=True)
            local_source = job_spool / song_name

            facts = remote.facts(remote_input)
            remote.download(remote_input, local_source, int(facts['size']))

            result = convert_song(local_source, config)

            remote_output = str(PurePosixPath(output_folder) / song_name)
            remote.upload(result, remote_output)

            with _lock:
                job['completed_songs'].append({'song': song_name, 'output': remote_output})
                job['progress'] = round(index / total, 4)
                save_jobs(JOBS)

            shutil.rmtree(job_spool)
        except Exception as exc:
            with _lock:
                job['failed_songs'].append({'song': song_name, 'error': str(exc)})
                job['progress'] = round(index / total, 4)
                save_jobs(JOBS)

    with _lock:
        if job['failed_songs'] and not job['completed_songs']:
            job['status'] = 'failed'
        elif job['failed_songs']:
            job['status'] = 'completed_with_errors'
        else:
            job['status'] = 'completed'
        job['finished_at'] = time.time()
        save_jobs(JOBS)
