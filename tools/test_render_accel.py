"""Hybrid render preserves the existing filter graph and falls back safely."""
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import render_accel


def command(out, source='source.mp4'):
    return ['ffmpeg','-y','-i',str(source),'-i','audio.wav','-filter_complex',
        '[0:v]fps=24,scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,setsar=1[bg];[bg]subtitles=lyrics.ass[v];[1:a]adelay=1000:all=1[a]',
        '-map','[v]','-map','[a]','-t','120','-c:v','libx264','-movflags','+faststart',str(out)]


def test_cuda_candidates_preserve_audio_subtitles_crop_and_encoder(tmp_path):
    original=command(tmp_path/'out.mp4')
    choices=dict(render_accel.candidates(original,1920,1080,(1280,720)))
    assert set(choices)=={'nvdec+cuda-scale','nvdec','cuda-scale'}
    for name, cmd in choices.items():
        assert cmd[-1]==original[-1]
        assert cmd[cmd.index('-c:v')+1]=='libx264'
        graph=cmd[cmd.index('-filter_complex')+1]
        assert graph.endswith(';[bg]subtitles=lyrics.ass[v];[1:a]adelay=1000:all=1[a]')
        assert 'crop=1920:1080,setsar=1[bg]' in graph
        if name!='cuda-scale':
            assert cmd.index('-hwaccel')<cmd.index('-i')
            assert cmd[cmd.index('-hwaccel_output_format')+1]=='cuda'
    assert 'hwupload_cuda' in choices['cuda-scale'][choices['cuda-scale'].index('-filter_complex')+1]
    assert 'scale_cuda' not in original[original.index('-filter_complex')+1]


def test_no_acceleration_for_unknown_source_format(tmp_path):
    assert not render_accel.candidates(command(tmp_path/'out.mp4'),1920,1080,None)


def test_no_gpu_when_memory_is_low(tmp_path,monkeypatch):
    monkeypatch.setenv('KARAOKE_VIDEO_ACCEL','auto')
    out=tmp_path/'out.mp4';cmd=command(out)
    with patch('render_accel.gpu_headroom',return_value=False),patch('render_accel.probe') as probe,patch('render_accel.subprocess.run') as run:
        assert render_accel.render(cmd,out,tmp_path,background='source.mp4',width=1920,height=1080,video=True)=='software'
    probe.assert_not_called();run.assert_called_once_with(cmd,cwd=tmp_path,check=True)


def test_successful_probe_then_runtime_failure_discards_partial(tmp_path,monkeypatch):
    monkeypatch.setenv('KARAOKE_VIDEO_ACCEL','auto')
    out=tmp_path/'out.mp4';cmd=command(out)
    calls=[]
    def run(c,**kw):
        calls.append(c)
        if c!=cmd:
            out.write_bytes(b'invalid partial')
            raise subprocess.CalledProcessError(1,c)
        assert not out.exists()
        out.write_bytes(b'cpu result')
    with patch('render_accel.gpu_headroom',return_value=True),patch('render_accel.video_info',return_value=(1280,720)),patch('render_accel.probe',return_value=True),patch('render_accel.subprocess.run',side_effect=run):
        assert render_accel.render(cmd,out,tmp_path,background='source.mp4',width=1920,height=1080,video=True)=='software'
    assert len(calls)==2 and out.read_bytes()==b'cpu result'


def test_real_software_fallback_retains_video_and_audio(tmp_path,monkeypatch):
    import shutil, json
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg unavailable')
    src=tmp_path/'source.mp4';out=tmp_path/'out.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=24','-f','lavfi','-i','sine=frequency=440','-t','1','-c:v','libx264','-threads','1','-c:a','aac',str(src)],check=True)
    cmd=['ffmpeg','-v','error','-y','-i',str(src),'-filter_complex','[0:v]fps=24,scale=640:360:force_original_aspect_ratio=increase,crop=640:360,setsar=1[v]','-map','[v]','-map','0:a:0','-t','1','-c:v','libx264','-threads','1','-c:a','aac','-movflags','+faststart',str(out)]
    monkeypatch.setenv('KARAOKE_VIDEO_ACCEL','auto')
    with patch('render_accel.gpu_headroom',return_value=True),patch('render_accel.video_info',return_value=(320,180)),patch('render_accel.probe',return_value=False):
        assert render_accel.render(cmd,out,tmp_path,background=src,width=640,height=360,video=True)=='software'
    info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(out)]))
    v,a=info['streams'];assert (v['width'],v['height'],a['codec_type'])==(640,360,'audio')
