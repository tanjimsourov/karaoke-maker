"""Stage adapter around the existing converter; no duplicate separation/ASR engine."""
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time
from cloud.storage import sha256
from cloud.media import master, run, duration, validate, measure

ROOT = Path(__file__).resolve().parents[1]


def render_settings(encoder):
    style = os.environ.get('KARAOKE_COUNTDOWN_STYLE', 'arc')
    if style not in ('arc', 'circle'):
        raise ValueError('Countdown style must be arc or circle')
    colours = {
        'countdown_colour': os.environ.get('KARAOKE_COUNTDOWN_COLOUR', '#BB3794'),
        'highlight_colour': os.environ.get('KARAOKE_HIGHLIGHT_COLOUR', '#FFA500'),
    }
    if any(not re.fullmatch(r'#[0-9a-fA-F]{6}', value) for value in colours.values()):
        raise ValueError('Render colours must use #RRGGBB')
    return dict(intro_seconds=10, intro_countdown=True, countdown_style=style,
                encoder=encoder, preset='veryfast', crf=19, **colours)


def cleanup(root, scratch):
    if Path(root).is_symlink():
        raise ValueError('Refusing to clean a symlink')
    root, scratch = Path(root).resolve(), Path(scratch).resolve()
    if root.parent != scratch or not root.name.isalnum() or root.is_symlink():
        raise ValueError('Refusing cleanup outside one job scratch directory')
    if root.exists():
        shutil.rmtree(root)


def environment(root, device):
    env = dict(os.environ, KARAOKE_PROJECT_ROOT=str(ROOT), KARAOKE_DEVICE=device,
               KARAOKE_WORK_DIR=str(root/'work'), KARAOKE_OUTPUT_DIR=str(root/'exports'),
               KARAOKE_RENDER_WORK_DIR=str(root/'render'), KARAOKE_EXTRA_INPUT_DIRS='[]',
               KARAOKE_SERVER_CONCURRENT='1', TMPDIR=str(root/'tmp'), TMP=str(root/'tmp'), TEMP=str(root/'tmp'))
    env['KARAOKE_CHAR_ALIGNMENT'] = '1'
    (root/'tmp').mkdir(parents=True, exist_ok=True)
    return env


def stage(root, name, device):
    subprocess.run([sys.executable, '-u', '-m', 'cloud.engine', name, str(root)], cwd=ROOT,
                   env=environment(root, device), check=True)


def infer(root, request, storage):
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError('CUDA GPU is required; refusing silent CPU fallback')
    started = time.time()
    root.mkdir(parents=True)
    suffix = Path(request['source_key']).suffix.lower()
    if suffix not in ('.mp3', '.mp4', '.m4a', '.wav', '.mkv'):
        raise ValueError('Unsupported media source')
    source = root/('source' + suffix)
    storage.download(request['source_key'], source, request['source_sha256'])
    screen = request['source_type'] in ('zoom', 'singking')
    from tools.render_encoder import resolve_encoder
    from tools.project_runtime import FFMPEG
    encoder=resolve_encoder(os.environ.get('CLOUD_ENCODER','libx264'),str(FFMPEG))
    job = {'source': str(source), 'title': request['title'], 'artist': request['artist'],
           'language': request['language'], 'mode': 'zoom' if screen else 'music',
           'background': 'original' if request['source_type']=='mp4' else os.environ.get('CLOUD_BACKGROUND', 'assets/audio-bg/6.jpeg'),
           'profile': 'optimized', 'separation': {'model': request['model'], 'overlap': .25},
           'screen_profile': 'white-magenta' if request['source_type']=='singking' else 'white-blue',
           'audio_quality': {'threads': int(os.environ.get('CLOUD_THREADS', '2')), 'alternatives': []},
           'render': render_settings(encoder)}
    if request.get('lyrics_key'):
        storage.download(request['lyrics_key'], root/'lyrics.txt', request['lyrics_sha256'])
        job['lyrics'] = str(root/'lyrics.txt')
    (root/'job.json').write_text(json.dumps(job), encoding='utf-8')
    for name in ('separate', 'audio-qc', 'transcribe', 'align'):
        stage(root, name, 'cuda')
    info = {'gpu_seconds': time.time()-started, 'started_unix': started,
            'gpu': torch.cuda.get_device_name(0), 'torch': torch.__version__,
            'source_sha256': sha256(source)}
    (root/'inference.json').write_text(json.dumps(info))


def checkpoint(root, storage, name):
    archive = root.with_suffix('.tar')
    try:
        with tarfile.open(archive, 'w') as tar:
            tar.add(root, arcname=root.name, filter=lambda item: None if item.name.endswith('running.lock') else item)
        asset = storage.upload(archive, name)
        asset['workspace_root'] = str(root.resolve())
        return asset
    finally:
        archive.unlink(missing_ok=True)


def restore(root, storage, asset):
    root = root.resolve()
    old_root = Path(asset.get('workspace_root', str(root)))
    archive = root.with_suffix('.tar')
    try:
        storage.download(asset['key'], archive, asset['sha256'])
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            # Validate every entry before extracting any data; reject links and traversal.
            for item in members:
                parts = Path(item.name).parts
                if not parts or parts[0] != old_root.name or '..' in parts or not (item.isdir() or item.isfile()):
                    raise ValueError('Unsafe checkpoint archive member')
                relative = Path(*parts[1:])
                target = (root/relative).resolve()
                if not target.is_relative_to(root):
                    raise ValueError('Unsafe checkpoint archive member')
                item.name = str(Path(root.name)/relative)
            tar.extractall(root.parent, members=members, filter='data')
        # Stage metadata uses absolute filenames. Rebase paths, never media bytes or lyrics.
        def relocate(value):
            if isinstance(value, str):
                old = str(old_root)
                if value == old or value.startswith(old + '/') or value.startswith(old + '\\'):
                    return str(root) + value[len(old):]
            if isinstance(value, dict):
                return {k: relocate(v) for k, v in value.items()}
            if isinstance(value, list):
                return [relocate(v) for v in value]
            return value
        for metadata in root.rglob('*.json'):
            data = json.loads(metadata.read_text(encoding='utf-8'))
            moved = relocate(data)
            if moved != data:
                metadata.write_text(json.dumps(moved, ensure_ascii=False), encoding='utf-8')
        work_path = root/'work-path.txt'
        if work_path.exists():
            work_path.write_text(relocate(work_path.read_text()), encoding='utf-8')
    finally:
        archive.unlink(missing_ok=True)


def cues(rows, offset=10, language='en'):
    from cloud.lyrics import syllables
    result = []
    for index, row in enumerate(rows):
        words = []
        for word in row.get('words', []):
            text = word.get('word', word.get('text', ''))
            start, end = word.get('start'), word.get('end')
            if start is None or end is None or end <= start:
                raise ValueError('Cannot publish untimed lyric words')
            cue = {'text': text, 'start_ms': round((start+offset)*1000), 'end_ms': round((end+offset)*1000)}
            cue['syllables'] = syllables(row,word,language,offset)
            if word.get('sweep'):
                cue['sweep'] = [[round((t+offset)*1000), progress] for t, progress in word['sweep']]
            words.append(cue)
        if not words and row.get('text', '').strip():
            raise ValueError('Cannot publish lyric line without word timing')
        if words:
            result.append({'line_index': index, 'part': row.get('part', 'singer_lead'),
                           'start_ms': words[0]['start_ms'], 'end_ms': words[-1]['end_ms'], 'words': words})
    return result


def publish(root, job_id, request, storage):
    started = time.time()
    work = Path((root/'work-path.txt').read_text().strip())
    if not work.resolve().is_relative_to(root.resolve()):
        raise ValueError('Invalid work checkpoint')
    cfg = json.loads((root/'context.json').read_text())
    output = root/'delivery'; output.mkdir()
    backing = Path(cfg['zoom_video'])
    loudness = master(backing, output/'master.wav')
    # Audio is the player's sole clock. Same introduction offset for audio and lyric cues.
    run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', output/'master.wav', '-af', 'adelay=10000:all=1',
         '-c:a', 'aac', '-b:a', '192k', output/'instrumental.m4a'])
    run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', cfg['align_audio'], '-af', 'adelay=10000:all=1',
         '-c:a', 'aac', '-b:a', '192k', output/'vocal-guide.m4a'])
    validate(output/'instrumental.m4a')
    encoded = measure(output/'instrumental.m4a')
    if float(encoded['input_tp']) > -.9 or abs(float(encoded['input_i'])+14) > 1:
        raise ValueError('Encoded audio failed loudness/peak verification')
    rows = json.loads((work/'aligned.json').read_text())
    sys.path.insert(0,str(ROOT/'tools'))
    from zoom_local_pipeline import assign_parts, audio
    from beats import detect_beats
    rows = assign_parts(rows,json.loads((work/'transcript.json').read_text()))
    lyrics = cues(rows,language=cfg['language'])
    bpm,beat_times = detect_beats(audio(output/'master.wav'))
    (output/'lyrics.json').write_text(json.dumps(lyrics, ensure_ascii=False), encoding='utf-8')
    assets = {}
    prefix = f'published/{request["tenant_id"]}/{job_id}/'
    if request['delivery'] in ('mp4', 'both'):
        stage(root, 'preview', 'cpu')
        preview = Path(json.loads((work/'preview-validation.json').read_text())['output'])
        target = output/'karaoke.mp4'
        # Preserve original rendered frames/intro/logo; replace only its backing audio with the mastered stem.
        run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', preview, '-i', output/'instrumental.m4a',
             '-map', '0:v:0', '-map', '1:a:0', '-c', 'copy', '-movflags', '+faststart', target])
        if target.stat().st_size >= 99_000_000:
            budget = int((96_000_000*8/duration(target))-192000)
            if budget < 100000:
                raise ValueError('Duration too long for configured 100 MB delivery cap')
            small = output/'small.mp4'
            run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', target, '-c:v', 'libx264', '-preset', 'veryfast',
                 '-b:v', str(budget), '-maxrate', str(budget), '-bufsize', str(2*budget), '-c:a', 'copy',
                 '-movflags', '+faststart', small])
            small.replace(target)
        if target.stat().st_size >= 100_000_000:
            raise ValueError('Output exceeds 100 MB; refusing publication')
        validate(target)
        if abs(duration(target)-duration(output/'instrumental.m4a')) > .3:
            raise ValueError('Video/audio duration mismatch')
        assets['video'] = storage.upload(target, prefix+'karaoke.mp4', 'video/mp4')
    for role, filename, mime in [('instrumental','instrumental.m4a','audio/mp4'),
                                 ('vocal_guide','vocal-guide.m4a','audio/mp4'),
                                 ('lyrics','lyrics.json','application/json')]:
        assets[role] = storage.upload(output/filename, prefix+filename, mime)
    logo = Path(os.environ.get('KARAOKE_LOGO',ROOT/'assets/logo-karaoke-cmyk-transparent.png'))
    assets['logo'] = storage.upload(logo,prefix+'logo.png','image/png')
    theme = Path(os.environ.get('CLOUD_BACKGROUND',ROOT/'assets/audio-bg/6.jpeg'))
    if not theme.is_absolute():theme=ROOT/theme
    if theme.is_file() and theme.suffix.lower() in ('.jpg','.jpeg','.png'):
        assets['background'] = storage.upload(theme,prefix+'background'+theme.suffix,
                                              'image/png' if theme.suffix.lower()=='.png' else 'image/jpeg')
    from project_runtime import font_file
    assets['font'] = storage.upload(font_file(),prefix+'karaoke-font.ttf','font/ttf')
    inference = json.loads((root/'inference.json').read_text())
    manifest = {'schema_version': 1, 'track_id': job_id, 'title': request['title'], 'artist': request['artist'],
                'isrc':request.get('isrc'),
                'language': cfg['language'], 'duration_ms': round(duration(output/'instrumental.m4a')*1000),
                'assets': assets, 'lyrics': lyrics, 'lyric_format': 'word-json', 'offset_ms': 10000,
                'font_family': 'DejaVu Sans', 'color_palette': {'inactive_text':'#FFFFFF','singer_lead':cfg['render']['highlight_colour'],
                    'singer_duet':'#38BDF8','M':cfg['render']['highlight_colour'],'F':'#38BDF8','D':'#BB3794',
                    'countdown':cfg['render']['countdown_colour']}, 'mastering': loudness,
                'bpm':bpm, 'beat_times_ms':[round((t+10)*1000) for t in beat_times],
                'syllabification':'dictionary boundaries on aligned characters; word fallback where unavailable',
                'quality': {'automatic_lyrics': not bool(request.get('lyrics_key')), 'listening_verified':False,
                            'syllable_alignment_verified':False, 'instrument_preservation_verified':False},
                'metrics': {**inference, 'cpu_seconds':time.time()-started,
                            'elapsed_seconds':time.time()-inference['started_unix']}}
    if request.get('beats_per_bar') is not None and request.get('first_downbeat_ms') is not None:
        first=request['first_downbeat_ms']/1000
        index=min(range(len(beat_times)),key=lambda i:abs(beat_times[i]-first)) if beat_times else None
        manifest['bar_grid']=[{'time_ms':round((t+10)*1000),'bar':1+(i-index)//request['beats_per_bar'],
                              'beat':1+(i-index)%request['beats_per_bar']} for i,t in enumerate(beat_times)
                              if index is not None and i>=index]
        manifest['bar_grid_basis']='estimated beats with user-supplied meter and first downbeat'
    (output/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    assets['manifest'] = storage.upload(output/'manifest.json', prefix+'manifest.json', 'application/json')
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage'); parser.add_argument('root', type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT/'tools'))
    from workflow import normalize, execute, context
    from argparse import Namespace
    spec = json.loads((args.root/'job.json').read_text())
    job, folder = normalize(spec, ROOT)
    if args.stage == 'preview' and (args.root/'work-path.txt').exists():
        folder = Path((args.root/'work-path.txt').read_text()).resolve()
        if not folder.is_relative_to(args.root.resolve()) or not folder.is_dir():
            raise ValueError('Invalid checkpoint work path')
    execute(args.stage, job, folder, Namespace(parallel_stages=False, draft_export=True, verify_output=False))
    (args.root/'work-path.txt').write_text(str(folder))
    (args.root/'context.json').write_text(json.dumps(context(job, folder)))


if __name__ == '__main__':
    main()
