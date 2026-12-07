from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_docker_build_includes_screening_and_shared_startup():
    docker = (ROOT/'Dockerfile.batch-api').read_text(encoding='utf-8-sig')
    assert 'install_dependencies.sh' in docker
    assert 'batch_api/start.sh' in docker
    assert 'tools/library_analysis/requirements.txt' in docker
    assert (ROOT/'batch_api'/'screen-python.sh').is_file()


def test_vast_installer_does_not_launch_nested_docker():
    installer = (ROOT/'install_vast_batch.sh').read_text(encoding='utf-8')
    assert 'batch_api/install_dependencies.sh' in installer
    assert 'batch_api/start.sh' in installer
    assert 'docker compose' not in installer


def test_existing_env_can_be_upgraded_without_changing_token(tmp_path):
    import shutil
    import subprocess
    (tmp_path/'batch_api').mkdir()
    shutil.copyfile(ROOT/'batch_api/create_env.sh',tmp_path/'batch_api/create_env.sh')
    config=tmp_path/'.env.batch-api'
    config.write_text('BATCH_API_TOKEN=existing-private-token\nBATCH_WORKERS_PER_GPU=1\nCLOUD_ENCODER=auto\nBATCH_API_PORT=9123\n')
    subprocess.run(['bash',str(tmp_path/'batch_api/create_env.sh'),'--max-throughput'],check=True,capture_output=True)
    env=dict(line.split('=',1) for line in config.read_text().splitlines())
    assert env['BATCH_API_TOKEN']=='existing-private-token'
    assert env['BATCH_API_PORT']=='9123'
    assert env['BATCH_GPU_DEVICES']=='0,1'
    assert env['BATCH_MAX_FILES']=='20'
    assert env['BATCH_WORKERS_PER_GPU']=='10'
    assert env['KARAOKE_SERVER_THREADS']=='1'
    assert env['CLOUD_ENCODER']=='h264_nvenc'
    assert config.stat().st_mode & 0o777 == 0o600
