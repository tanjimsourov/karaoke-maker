"""Cold-clone and GPU concurrency configuration regressions (no real GPU needed)."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import threading
import time

import pytest
import yaml
from batch_api import pipeline

ROOT=Path(__file__).resolve().parent


def test_start_creates_secret_once_and_runs_installer(tmp_path):
    shutil.copyfile(ROOT/'start',tmp_path/'start')
    installer=tmp_path/'install_unified.sh'
    installer.write_text('#!/bin/bash\nprintf ready > launched\n')
    env={**os.environ,'UNIFIED_API_KEY':'ExamplePrivate@%987654321'}
    proc=subprocess.run(['bash',str(tmp_path/'start')],cwd=tmp_path.parent,env=env,capture_output=True,text=True)
    assert proc.returncode==0,proc.stderr
    assert (tmp_path/'launched').read_text()=='ready'
    secret=tmp_path/'.env.unified.secret'
    assert secret.read_text()=='UNIFIED_API_KEY=ExamplePrivate@%987654321\n'
    assert secret.stat().st_mode & 0o777 == 0o600
    assert env['UNIFIED_API_KEY'] not in proc.stdout+proc.stderr
    env.pop('UNIFIED_API_KEY')
    subprocess.run(['bash',str(tmp_path/'start')],cwd=tmp_path.parent,env=env,check=True,capture_output=True)
    assert secret.read_text()=='UNIFIED_API_KEY=ExamplePrivate@%987654321\n'


def test_ignore_rules_keep_required_source_and_exclude_runtime(tmp_path):
    shutil.copyfile(ROOT/'.gitignore',tmp_path/'.gitignore')
    subprocess.run(['git','init','-q',str(tmp_path)],check=True)
    keep=['.env.unified','.env.unified.secret.example','start','install_unified.sh','compose.unified.yml','Dockerfile.k2','Dockerfile.batch-api','Dockerfile.gateway','assets/logo-karaoke-cmyk-transparent.png','assets/font.ttf','assets/audio-bg/6.jpeg','config/content-checker.json','config/ftp-gpu.example.json','tools/library_analysis/requirements.txt','unified/k2_start.sh','batch_api/client.py']
    ignore=['.env','.env.docker','.env.unified.secret','.env.unified.secret.bak','processed_songs.csv','processed_songs.csv.abc.tmp','config/ftp-gpu.h100.json','config/ftp-human.json','ftp-gpu.h100_instance.json','server-backup.zip','deployment/h100-hardened/batch_loop.sh','deployment/h100-hardened/ftp-gpu.h100.json','unified-runtime/tls/ca.key','batch-data/a/input/song.mp4','models/k2/model.gguf','inputs/song.mp4']
    for name in keep+ignore:
        p=tmp_path/name;p.parent.mkdir(parents=True,exist_ok=True);p.touch()
    for name in keep:
        assert subprocess.run(['git','check-ignore','-q',name],cwd=tmp_path).returncode==1,name
    for name in ignore:
        assert subprocess.run(['git','check-ignore','-q',name],cwd=tmp_path).returncode==0,name


def test_per_gpu_slots_and_separate_nvenc_pool(tmp_path,monkeypatch):
    monkeypatch.setenv('BATCH_GPU_STAGE_SLOTS','0:2,1:1')
    monkeypatch.setenv('BATCH_GPU_RENDER_SLOTS','0:2,1:1')
    a=pipeline.worker_environment(tmp_path/'a',{'gpu':'0','threads':1})
    b=pipeline.worker_environment(tmp_path/'b',{'gpu':'1','threads':1})
    assert a['KARAOKE_CLOUD_GPU_SLOTS']=='2' and b['KARAOKE_CLOUD_GPU_SLOTS']=='1'
    assert a['KARAOKE_CLOUD_RENDER_SLOTS']=='2' and b['KARAOKE_CLOUD_RENDER_SLOTS']=='1'
    assert a['KARAOKE_CLOUD_RENDER_POOL']!=a['KARAOKE_CLOUD_GPU_POOL']
    assert a['KARAOKE_CLOUD_RENDER_POOL']!=b['KARAOKE_CLOUD_RENDER_POOL']
    monkeypatch.setenv('BATCH_GPU_STAGE_SLOTS','0:7,1:1')
    with pytest.raises(ValueError):pipeline.worker_environment(tmp_path/'bad',{'gpu':'0','threads':1})


def test_two_render_slots_do_not_block_on_heavy_pool(tmp_path,monkeypatch):
    sys.path.insert(0,str(ROOT/'tools'))
    import stage_metrics,model_queue
    from functools import partial
    monkeypatch.setenv('KARAOKE_CLOUD_GPU_SLOTS','1')
    monkeypatch.setenv('KARAOKE_CLOUD_GPU_POOL','gpu-test')
    monkeypatch.setenv('KARAOKE_CLOUD_RENDER_SLOTS','2')
    monkeypatch.setenv('KARAOKE_CLOUD_RENDER_POOL','render-test')
    monkeypatch.setenv('KARAOKE_GUARD_GPU_RENDER','1')
    monkeypatch.setenv('KARAOKE_DEVICE','cuda')
    monkeypatch.setenv('KARAOKE_GPU_MIN_FREE_MIB','0')
    monkeypatch.setenv('KARAOKE_RENDER_MIN_FREE_MIB','0')
    monkeypatch.setattr(model_queue,'resource_slots',partial(model_queue.resource_slots,root=tmp_path))
    barrier=threading.Barrier(3,timeout=4)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(stage_metrics.call,tmp_path/str(i),stage,barrier.wait) for i,stage in enumerate(['separation','render','render'])]
        for f in futures:f.result(timeout=6)


def test_compose_gateway_waits_for_authenticated_readiness():
    cfg=yaml.safe_load((ROOT/'compose.unified.yml').read_text())['services']
    assert cfg['gateway']['healthcheck']['test']==['CMD','python','-m','unified.gateway','--check']
    assert cfg['k2']['cpus']==7.68 and cfg['karaoke']['cpus']==23.36
    assert cfg['k2']['mem_limit']=='30936000000b' and cfg['karaoke']['mem_limit']=='94097000000b'
