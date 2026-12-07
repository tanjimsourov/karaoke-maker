import json
from pathlib import Path
from unittest.mock import patch

import pytest
from batch_api import pipeline

ROOT=Path(__file__).resolve().parents[1]


def test_explicit_encoder_modes():
    assert pipeline._encoder({})=='h264_nvenc'
    assert pipeline._encoder({'CLOUD_ENCODER':'libx264'})=='libx264'
    with pytest.raises(ValueError):pipeline._encoder({'CLOUD_ENCODER':'invalid'})


def test_nvenc_probe_cannot_silently_fall_back():
    from subprocess import CompletedProcess
    with patch.object(pipeline.subprocess,'run',return_value=CompletedProcess([],1,b'',b'NVENC missing')):
        with pytest.raises(RuntimeError,match='NVENC'):pipeline.require_nvenc({'CUDA_VISIBLE_DEVICES':'1'})


def test_workspaces_isolate_song_reports_and_gpu():
    import tempfile
    with tempfile.TemporaryDirectory() as temp:
        work=Path(temp)/'generated'
        with patch.dict(pipeline.os.environ,{'CONTENT_CHECKER_CONFIG':str(ROOT/'config/content-checker.json')}):
            env=pipeline.worker_environment(work,{'gpu':'1','threads':1})
        cfg=json.loads(Path(env['CONTENT_CHECKER_CONFIG']).read_text())
        assert Path(cfg['reports']).is_relative_to(work)
        assert Path(cfg['models_base']).is_absolute()
        assert env['CUDA_VISIBLE_DEVICES']=='1'
        assert env['CLOUD_ENCODER']=='h264_nvenc'


def test_default_maximum_workers_and_gpu_encoder():
    settings=dict(line.split('=',1) for line in (ROOT/'.env.batch-api.example').read_text().splitlines() if '=' in line)
    assert settings['BATCH_WORKERS_PER_GPU']=='10'
    assert settings['BATCH_GPU_DEVICES']=='0,1'
    assert settings['BATCH_MAX_FILES']=='20'
    assert settings['CLOUD_ENCODER']=='h264_nvenc'
