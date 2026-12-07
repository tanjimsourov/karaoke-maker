"""Cloud-only batch using the existing converter; keep reusable ASS/audio assets."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))


def run(command, **kwargs):
    print('[COMMAND]', subprocess.list2cmdline(list(map(str, command))), flush=True)
    subprocess.run(list(map(str, command)), check=True, **kwargs)


def main():
    if not Path('/content').is_dir() and not os.environ.get('KARAOKE_CLOUD_HOST'):
        raise RuntimeError('Run in Colab or set KARAOKE_CLOUD_HOST on the cloud host')
    config = json.loads((ROOT / 'cloud-songs.json').read_text())
    outputs = ROOT / 'out/transparent-audio'
    outputs.mkdir(parents=True, exist_ok=True)
    statuses = []
    for item in config:
        started = time.time()
        slug = item['id']
        delivery = outputs / slug
        if (delivery / 'manifest.json').exists():
            prior = json.loads((delivery / 'manifest.json').read_text())
            if all((delivery / name).is_file() and hashlib.sha256((delivery / name).read_bytes()).hexdigest() == digest
                   for name, digest in prior['files'].items()):
                print('[SKIP COMPLETE]', slug, flush=True)
                continue
        job = { 'source': str(ROOT / item['source']), 'artist': item['artist'],
            'title': item['title'], 'language': item['language'], 'mode': 'music',
            'background': str(ROOT / 'assets/audio-bg/6.jpeg'), 'profile': 'optimized',
            'transcription_model': 'small', 'separation': {'model': 'htdemucs', 'overlap': .25},
            'audio_quality': {'threads': 2, 'alternatives': []},
            'render': {'canvas': '1920x1080', 'fps': 25, 'preset': 'veryfast',
                       'video_bitrate': 1500000, 'intro_seconds': 10, 'intro_countdown': True,
                       'highlight_colour': '#00AEEF', 'countdown_colour': '#BB3794'} }
        spec = ROOT / ('cloud-' + slug + '.json')
        spec.write_text(json.dumps(job))
        try:
            print('[SONG START]', slug, flush=True)
            env = {**os.environ, 'KARAOKE_OUTPUT_DIR': str(ROOT / 'out/cloud-staging'),
                   'KARAOKE_LOGO': str(ROOT / 'assets/logo-karaoke-cmyk-transparent.png')}
            from workflow import normalize, context, execute
            from zoom_local_pipeline import reviewed_ass, run_renderer, loudness_gain
            normalized, folder = normalize(job, ROOT)
            for stage in ('separate', 'audio-qc', 'transcribe'):
                run([sys.executable, '-u', ROOT / 'karaoke.py', stage, '--job', spec,
                     '--keep-work'], cwd=ROOT, env=env)
            cfg = context(normalized, folder)
            try:
                reviewed_ass(cfg, folder)  # Validates the cached audio/transcript binding.
                print('[REUSE ALIGNED ASSET]', folder, flush=True)
            except (FileNotFoundError, ValueError):
                execute('align', normalized, folder, SimpleNamespace(draft_export=True, parallel_stages=False))
            cfg = context(normalized, folder)
            (folder / 'lyrics.ass').write_text(reviewed_ass(cfg, folder), encoding='utf-8')
            options = run_renderer(cfg, folder, ROOT / 'out/ass-assets', slug + '.mp4', ass_only=True)
            print('[ASSET FOLDER]', folder, flush=True)
            # The exported audio includes the exact same introduction offset as ASS.
            ass = Path(os.environ.get('KARAOKE_RENDER_WORK_DIR', ROOT / 'work/bowlnfun')) / folder.name / 'karaoke.ass'
            if not ass.is_file():
                raise RuntimeError('Renderer did not retain its timed ASS lyric asset')
            original = folder / 'original-ass.sha256'
            if original.exists():
                if hashlib.sha256(ass.read_bytes()).hexdigest() != original.read_text():
                    raise ValueError('Transparent export changed the existing lyric style/timings')
                print('[ASS MATCH] Exact existing rendered lyric asset retained', flush=True)
            delivery.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ass, delivery / 'lyrics.ass')
            backing = Path(cfg['zoom_video'])
            audio_duration = float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                'format=duration', '-of', 'default=nw=1:nk=1', str(backing)], text=True))
            filters = []
            if options['loudness_lufs'] is not None:
                filters.append(f"volume={loudness_gain(backing, options['loudness_lufs']):.2f}dB")
            if options['fade_in']:
                filters.append(f"afade=t=in:st=0:d={options['fade_in']:g}")
            if options['fade_out']:
                filters.append(f"afade=t=out:st={max(0, audio_duration-options['fade_out']):.3f}:d={options['fade_out']:g}")
            filters.append(f"adelay={round(options['intro_seconds']*1000)}:all=1")
            run(['ffmpeg', '-v', 'error', '-y', '-i', backing, '-vn', '-af', ','.join(filters), '-c:a', 'libmp3lame',
                 '-b:a', '192k', delivery / 'karaoke.mp3'])
            # Alpha video is supplementary; ASS remains the lossless timing/style asset.
            duration = audio_duration + options['intro_seconds']
            run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                 f'color=c=black@0:s=1920x1080:r=25:d={duration},format=rgba',
                 '-vf', f"ass='{(delivery / 'lyrics.ass').as_posix()}':alpha=1",
                 '-an', '-c:v', 'libvpx-vp9', '-pix_fmt', 'yuva420p', '-auto-alt-ref', '0',
                 '-deadline', 'realtime', '-cpu-used', '8', '-crf', '35', '-b:v', '0',
                 delivery / 'lyrics-transparent.webm'])
            run(['ffmpeg', '-v', 'error', '-xerror', '-c:v', 'libvpx-vp9', '-i',
                 delivery / 'lyrics-transparent.webm', '-f', 'null', '-'])
            samples = []
            for at in (duration * .25, duration * .5, duration * .75):
                alpha = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(at),
                    '-c:v', 'libvpx-vp9', '-i', str(delivery / 'lyrics-transparent.webm'),
                    '-vf', 'alphaextract', '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'])
                if not alpha or min(alpha) != 0:
                    raise RuntimeError('Transparent surroundings not present in decoded overlay')
                samples.append({'at': at, 'alpha_min': min(alpha), 'alpha_max': max(alpha)})
            if not any(x['alpha_max'] > 0 for x in samples):
                raise RuntimeError('Overlay sample has no visible lyric content')
            (delivery / 'transparency-check.json').write_text(json.dumps(samples, indent=2))
            versions = subprocess.check_output([sys.executable, '-m', 'pip', 'freeze'], text=True)
            (delivery / 'dependency-versions.txt').write_text(versions)
            shutil.copyfile(ROOT / 'tools/transparent_audio_player.html', delivery / 'player.html')
            from project_runtime import font_file
            shutil.copyfile(font_file(), delivery / 'karaoke-font.ttf')
            files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in delivery.iterdir() if p.is_file() and p.name != 'manifest.json'}
            manifest = {**item, 'files': files, 'seconds': time.time() - started,
                        'songId': slug, 'lyricDelayMs': 0, 'audioUrl': 'karaoke.mp3',
                        'lyrics': {'format': 'ass', 'url': 'lyrics.ass'},
                        'fontUrls': ['karaoke-font.ttf'],
                        'overlay': 'lyrics-transparent.webm', 'automatic_lyrics': True,
                        'listening_verified': False}
            (delivery / 'manifest.json').write_text(json.dumps(manifest, indent=2))
            statuses.append({'song': slug, 'status': 'complete'})
        except Exception as exc:
            statuses.append({'song': slug, 'status': 'failed', 'error': str(exc)})
            print('[SONG FAILED]', slug, str(exc), flush=True)
        (outputs / 'batch-status.json').write_text(json.dumps(statuses, indent=2))
    shutil.make_archive(str(ROOT / 'voxnova-transparent-results'), 'zip', outputs)
    return int(any(x['status'] == 'failed' for x in statuses))


if __name__ == '__main__':
    raise SystemExit(main())
