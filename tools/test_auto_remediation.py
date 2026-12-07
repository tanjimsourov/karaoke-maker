"""Regression tests for the unattended batch-content remediation path."""
import json
import shutil
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from content_gate import require_content_screen


def _scan(responses):
    responses = iter(responses)
    def run(command, **kwargs):
        code, report = next(responses)
        result = Path(command[command.index('--result-file') + 1])
        result.write_text(json.dumps({'reports': [report]}))
        return SimpleNamespace(returncode=code)
    return run


def _flag(t=3, **extra):
    return {'status': 'complete', 'duration_seconds': 20,
            'source_sha256': 'original', 'findings': [{'timestamp_s': t}], **extra}


def test_persistent_findings_use_verified_neutral_background(monkeypatch):
    monkeypatch.setenv('CONTENT_FLAG_ACTION', 'blur')
    monkeypatch.setenv('CONTENT_BLUR_FALLBACK', 'neutral')
    clean = {'status': 'complete', 'findings': []}
    with patch('content_gate.screening_slot', return_value=nullcontext()), \
         patch('content_gate.subprocess.run', side_effect=_scan([(2,_flag()),(2,_flag(8)),(2,_flag(12)),(0,clean)])) as scan, \
         patch('content_blur.create', return_value=Path('blur.mp4')) as blur, \
         patch('content_blur.create_neutral', return_value=Path('neutral.mp4'), create=True) as neutral:
        assert require_content_screen('source.mp4') == Path('neutral.mp4')
        assert [c.kwargs['radius'] for c in blur.call_args_list] == [40,96]
        neutral.assert_called_once()
        assert scan.call_args.args[0][scan.call_args.args[0].index('--source')+1] == 'neutral.mp4'


@pytest.mark.parametrize('last', [(2, _flag()), (2, {'status':'partial','findings':[]}), (0, {'status':'complete','review':'rejected','findings':[]})])
def test_neutral_verification_never_bypasses_policy(monkeypatch, last):
    monkeypatch.setenv('CONTENT_FLAG_ACTION', 'blur')
    monkeypatch.setenv('CONTENT_BLUR_FALLBACK', 'neutral')
    with patch('content_gate.screening_slot', return_value=nullcontext()), \
         patch('content_gate.subprocess.run', side_effect=_scan([(2,_flag()),(2,_flag()),(2,_flag()),last])), \
         patch('content_blur.create', return_value=Path('blur.mp4')), \
         patch('content_blur.create_neutral', return_value=Path('neutral.mp4'), create=True) as neutral:
        with pytest.raises(RuntimeError):
            require_content_screen('source.mp4')
        neutral.assert_called_once()


def test_real_neutral_background_has_no_source_pixels_or_audio(tmp_path, monkeypatch):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg required')
    from content_blur import create_neutral
    source = tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=red:s=320x180:r=24',
                    '-t','1.1','-c:v','libx264','-threads','1',str(source)],check=True)
    monkeypatch.setenv('KARAOKE_FFMPEG_THREADS','2')
    report = {'status':'complete','duration_seconds':1.1,'source_sha256':'original','findings':[{'timestamp_s':.2}]}
    output = create_neutral(source, report)
    info = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(output)]))
    assert [s['codec_type'] for s in info['streams']] == ['video']
    assert abs(float(info['format']['duration'])-1.1) <= 1/24+.001
    frame = subprocess.check_output(['ffmpeg','-v','error','-i',str(output),'-frames:v','1','-vf','scale=1:1','-f','rawvideo','-pix_fmt','rgb24','-'])
    assert max(frame)-min(frame) <= 10 and max(frame)<40
    assert source.is_file()


def test_each_scan_checks_gpu_headroom_inside_screening_lock(monkeypatch):
    monkeypatch.setenv('CONTENT_FLAG_ACTION','blur')
    monkeypatch.setenv('CONTENT_BLUR_FALLBACK','neutral')
    monkeypatch.setenv('KARAOKE_DEVICE','cuda')
    monkeypatch.setenv('KARAOKE_GPU_SCREEN_MIN_FREE_MIB','9216')
    clean = {'status':'complete','findings':[]}
    with patch('content_gate.screening_slot',return_value=nullcontext()), \
         patch('stage_metrics.gpu_memory_admission') as admission, \
         patch('content_gate.subprocess.run',side_effect=_scan([(2,_flag()),(0,clean)])), \
         patch('content_blur.create',return_value=Path('blur.mp4')):
        assert require_content_screen('source.mp4') == Path('blur.mp4')
        assert admission.call_count == 2
        assert all(c.kwargs=={'min_free_mib':9216} for c in admission.call_args_list)


def test_server_screening_only_reserves_gpu_during_actual_scan(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from functools import partial
    from model_queue import resource_slots
    from stage_metrics import call
    from content_gate import require_content_screen
    monkeypatch.setenv('KARAOKE_SERVER_CONCURRENT', '1')
    monkeypatch.setenv('KARAOKE_DEVICE', 'cuda')
    monkeypatch.setenv('KARAOKE_CLOUD_GPU_SLOTS', '1')
    monkeypatch.setenv('KARAOKE_CLOUD_GPU_POOL', 'gpu-test')
    monkeypatch.setenv('CONTENT_FLAG_ACTION', 'blur')
    monkeypatch.setenv('CONTENT_BLUR_FALLBACK', 'neutral')
    monkeypatch.setenv('CLOUD_ENCODER', 'libx264')
    monkeypatch.setenv('KARAOKE_GPU_SCREEN_MIN_FREE_MIB', '9216')
    monkeypatch.setenv('KARAOKE_CLOUD_RENDER_SLOTS', '1')
    monkeypatch.setenv('KARAOKE_CLOUD_RENDER_POOL', 'cpu-render')
    slots = partial(resource_slots, root=tmp_path)
    lock_entries = []
    @contextmanager
    def screening_lock(*args):
        # A waiting job must not hold the GPU slot before its screen turn.
        with slots('gpu-test', 1, timeout=0):
            lock_entries.append('free')
        yield
    actual_scan = _scan([(2, _flag()), (0, {'status':'complete','findings':[]})])
    def scan(command, **kwargs):
        with pytest.raises(TimeoutError):
            with slots('gpu-test', 1, timeout=0):
                pass
        return actual_scan(command, **kwargs)
    def blur(*args, **kwargs):
        # CPU remediation must leave room for the next GPU inference task.
        with pytest.raises(TimeoutError):
            with slots('cpu-render', 1, timeout=0):
                pass
        with slots('gpu-test', 1, timeout=0):
            return Path('blur.mp4')
    with patch('content_gate.screening_slot', side_effect=screening_lock), \
         patch('model_queue.resource_slots', side_effect=slots), \
         patch('stage_metrics.gpu_memory_admission') as admission, \
         patch('content_gate.subprocess.run', side_effect=scan), \
         patch('content_blur.create', side_effect=blur):
        assert call(tmp_path/'job', 'content_screening', require_content_screen, 'source.mp4') == Path('blur.mp4')
    assert lock_entries == ['free', 'free']
    assert admission.call_count == 2


def test_next_song_can_screen_during_cpu_blur(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from functools import partial
    from threading import Event
    from model_queue import resource_slots
    from stage_metrics import call
    monkeypatch.setenv('KARAOKE_SERVER_CONCURRENT', '1')
    monkeypatch.setenv('KARAOKE_DEVICE', 'cuda')
    monkeypatch.setenv('KARAOKE_CLOUD_GPU_SLOTS', '1')
    monkeypatch.setenv('KARAOKE_CLOUD_GPU_POOL', 'gpu-test')
    monkeypatch.setenv('CONTENT_CHECKER_LOCK_DIR', str(tmp_path/'screen-lock'))
    monkeypatch.setenv('CONTENT_FLAG_ACTION', 'blur')
    monkeypatch.setenv('CLOUD_ENCODER', 'libx264')
    blur_started, other_done = Event(), Event()
    def scan(command, **kwargs):
        source = Path(command[command.index('--source') + 1]).name
        result = Path(command[command.index('--result-file') + 1])
        report = _flag() if source == 'first.mp4' else {'status':'complete','findings':[]}
        result.write_text(json.dumps({'reports':[report]}))
        return SimpleNamespace(returncode=2 if report['findings'] else 0)
    def blur(*args, **kwargs):
        blur_started.set()
        assert other_done.wait(5), 'second song could not screen while the first used CPU blur'
        return Path('blurred.mp4')
    def second():
        answer = call(tmp_path/'second', 'content_screening', require_content_screen, 'second.mp4')
        other_done.set()
        return answer
    with patch('model_queue.resource_slots', side_effect=partial(resource_slots, root=tmp_path)), \
         patch('stage_metrics.gpu_memory_admission'), \
         patch('content_gate.subprocess.run', side_effect=scan), \
         patch('content_blur.create', side_effect=blur), \
         ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(call, tmp_path/'first', 'content_screening', require_content_screen, 'first.mp4')
        assert blur_started.wait(5)
        b = pool.submit(second)
        assert a.result(timeout=10) == Path('blurred.mp4')
        assert b.result(timeout=10) is None


def test_blur_encoder_failure_uses_verified_neutral(monkeypatch):
    monkeypatch.setenv('CONTENT_FLAG_ACTION','blur')
    monkeypatch.setenv('CONTENT_BLUR_FALLBACK','neutral')
    clean={'status':'complete','findings':[]}
    with patch('content_gate.screening_slot',return_value=nullcontext()), \
         patch('content_gate.subprocess.run',side_effect=_scan([(2,_flag()),(0,clean)])), \
         patch('content_blur.create',side_effect=subprocess.CalledProcessError(1,'ffmpeg')), \
         patch('content_blur.create_neutral',return_value=Path('neutral.mp4')):
        assert require_content_screen('source.mp4')==Path('neutral.mp4')
