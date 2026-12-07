"""Single-GPU deployment and real encoder-fallback regression coverage."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from batch_api import pipeline
from unified.resources import plan

ROOT = Path(__file__).resolve().parents[1]


def test_single_gpu_resource_plan(monkeypatch):
    monkeypatch.setenv('UNIFIED_CPU_BUDGET', '6')
    monkeypatch.setenv('UNIFIED_RAM_BYTES', '32000000000')
    result = plan(list(range(48)))
    assert result['k2']['cpu'] == 1.44
    assert result['karaoke']['cpu'] == 4.38
    assert result['k2']['memory'] == 7680000000
    assert result['karaoke']['memory'] == 23360000000
    assert set(result['k2']['affinity']).isdisjoint(result['karaoke']['affinity'])
    assert set(result['reserve']['affinity']).isdisjoint(result['karaoke']['affinity'])


def test_auto_encoder_falls_back_only_after_real_probe():
    calls = []
    def run(command, **kwargs):
        encoder = command[command.index('-c:v') + 1]
        calls.append(encoder)
        return subprocess.CompletedProcess(command, int(encoder == 'h264_nvenc'), b'', b'Cannot load libnvidia-encode.so.1' if encoder == 'h264_nvenc' else b'')
    with patch.object(pipeline.subprocess, 'run', side_effect=run):
        assert pipeline.select_encoder({'CLOUD_ENCODER':'auto','CUDA_VISIBLE_DEVICES':'0'}) == 'libx264'
    assert calls == ['h264_nvenc','libx264']


def test_auto_encoder_prefers_working_gpu():
    with patch.object(pipeline.subprocess, 'run', return_value=subprocess.CompletedProcess([],0,b'',b'')) as run:
        assert pipeline.select_encoder({'CLOUD_ENCODER':'auto'}) == 'h264_nvenc'
    assert run.call_count == 1


def test_cpu_failure_is_not_treated_as_success():
    with patch.object(pipeline.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'',b'encoder missing')):
        with pytest.raises(RuntimeError,match='libx264'):
            pipeline.select_encoder({'CLOUD_ENCODER':'auto'})


def test_cpu_render_pool_and_job_settings(tmp_path, monkeypatch):
    monkeypatch.setenv('CLOUD_ENCODER','libx264')
    monkeypatch.setenv('KARAOKE_CPU_PRESET','superfast')
    monkeypatch.setenv('KARAOKE_RENDER_THREADS','2')
    monkeypatch.setenv('BATCH_CPU_RENDER_SLOTS','1')
    env = pipeline.worker_environment(tmp_path,{'gpu':'0','threads':1})
    assert env['KARAOKE_DEVICE']=='cuda'
    assert env['KARAOKE_CLOUD_RENDER_POOL']=='cpu-render'
    assert env['KARAOKE_CLOUD_RENDER_SLOTS']=='1'
    assert env['KARAOKE_FFMPEG_THREADS']=='2'
    assert env['KARAOKE_GUARD_GPU_RENDER']=='0'
    spec=pipeline.job_spec(tmp_path/'song.mp4',{},env['CLOUD_ENCODER'])
    assert spec['render']['encoder']=='libx264' and spec['render']['preset']=='superfast'
    assert spec['render']['canvas']=='1920x1080' and spec['render']['fps']=='source_capped'
    import json
    (tmp_path/'job.json').write_text(json.dumps(spec))
    assert pipeline.evidence(tmp_path)['requested_video_encoder']=='libx264'


def test_cpu_render_does_not_wait_for_gpu_memory(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/'tools'))
    from stage_metrics import call
    from contextlib import contextmanager
    locked=[]
    @contextmanager
    def pool(name,slots):
        locked.append((name,slots));yield
    monkeypatch.setenv('KARAOKE_CLOUD_RENDER_SLOTS','1')
    monkeypatch.setenv('KARAOKE_CLOUD_RENDER_POOL','cpu-render')
    monkeypatch.setenv('CLOUD_ENCODER','libx264')
    monkeypatch.setenv('KARAOKE_DEVICE','cuda')
    monkeypatch.setenv('KARAOKE_GUARD_GPU_RENDER','0')
    with patch('model_queue.resource_slots',side_effect=pool),patch('stage_metrics.gpu_memory_admission',side_effect=AssertionError('CPU render must not wait for VRAM')):
        assert call(tmp_path,'render',lambda:42)==42
    assert locked==[('cpu-render',1)]


@pytest.mark.parametrize('source_rate, expected', [(15,15), (24,24), (30,24), (60,24)])
def test_real_video_fps_cap(tmp_path, monkeypatch, source_rate, expected):
    import shutil
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'): pytest.skip('FFmpeg tools required')
    monkeypatch.syspath_prepend(str(ROOT/'tools'))
    from output_size import resolve_fps
    monkeypatch.setenv('KARAOKE_MAX_FPS','24')
    source=tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'testsrc2=size=320x180:rate={source_rate}',
        '-t','0.5','-c:v','libx264','-threads','1',str(source)],check=True)
    assert resolve_fps('source_capped',source)==expected
    output=tmp_path/'1080.mp4'
    subprocess.run(['ffmpeg','-v','error','-i',str(source),'-vf',f'fps={expected},scale=1920:1080',
        '-c:v','libx264','-preset','superfast','-threads:v','2','-crf','20',str(output)],check=True)
    import json
    result=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0',
        '-show_entries','stream=width,height,avg_frame_rate','-of','json',str(output)]))['streams'][0]
    from fractions import Fraction
    assert (result['width'],result['height'],Fraction(result['avg_frame_rate']))==(1920,1080,expected)


def test_new_profile():
    cfg=dict(line.split('=',1) for line in (ROOT/'.env.unified').read_text().splitlines() if line and not line.startswith('#'))
    assert cfg['BATCH_MAX_FILES']=='32' and cfg['BATCH_WORKERS_PER_GPU']=='4'
    assert cfg['BATCH_GPU_DEVICES']==cfg['K2_GPU_DEVICE']=='0'
    assert cfg['CLOUD_ENCODER']=='auto' and cfg['K2_CUDA_ARCH']=='86'
    assert cfg['UNIFIED_PUBLIC_IP']=='194.14.47.19'
    assert cfg['KARAOKE_MAX_FPS']=='24' and cfg['BATCH_CPU_RENDER_SLOTS']=='1'
    assert 'UNIFIED_API_KEY' not in cfg


def test_unused_vast_port_is_selected():
    from unified.ports import choose_port
    mapping={'VAST_TCP_PORT_22':'23363','VAST_TCP_PORT_8080':'30000','VAST_TCP_PORT_10100':'30001', 'VAST_TCP_PORT_10200':'443'}
    assert choose_port(8443,mapping,lambda port:True)==10200
    assert choose_port(8443,mapping,lambda port:port==10100)==10100
    with pytest.raises(RuntimeError):choose_port(8443,mapping,lambda port:False)


def test_profile_uses_two_guarded_gpu_stages_and_three_render_threads():
    cfg=dict(line.split('=',1) for line in (ROOT/'.env.unified').read_text().splitlines() if line and not line.startswith('#'))
    assert cfg['BATCH_GPU_STAGE_SLOTS']=='0:2'
    assert cfg['KARAOKE_RENDER_THREADS']=='3'
    assert cfg['CONTENT_FLAG_ACTION']=='blur'
    assert cfg['CONTENT_BLUR_FALLBACK']=='neutral'
    assert cfg['KARAOKE_GPU_SCREEN_MIN_FREE_MIB']=='9216'


def test_resource_affinity_can_use_fractional_cpu_budget(monkeypatch):
    monkeypatch.setenv('UNIFIED_CPU_BUDGET','6')
    monkeypatch.setenv('UNIFIED_RAM_BYTES','32000000000')
    ample=plan(range(48))
    assert len(ample['karaoke']['affinity'])==5
    assert ample['karaoke']['cpu']==4.38
    assert ample['karaoke']['memory']==23360000000
    narrow=plan(range(6))
    assert len(narrow['karaoke']['affinity'])==4
    assert len(narrow['k2']['affinity'])==2
    assert not set(narrow['karaoke']['affinity']) & set(narrow['k2']['affinity'])
    assert not set(narrow['karaoke']['affinity']) & set(narrow['reserve']['affinity'])
