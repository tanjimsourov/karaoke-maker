import csv
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from batch_api import client

ROOT = Path(__file__).resolve().parent


def test_completed_csv_records_success_once_and_excludes_failed(tmp_path):
    folders = [tmp_path / 'folder1', tmp_path / 'folder2']
    for f in folders:
        f.mkdir()
        (f / 'song.mp4').write_bytes(b'input')
    (folders[1] / 'failed.mp4').write_bytes(b'input')
    ledger = tmp_path / 'processed_songs.csv'
    settings = {'parallel': 20, 'source_type': 'mp4', 'completed_csv': ledger}
    def work(source, out, settings):
        return source.name != 'failed.mp4'
    with patch.object(client, 'run_file', work):
        assert client.process_folders(folders, settings) == 1
        assert client.process_folders(folders, settings) == 1
    with ledger.open(newline='', encoding='utf-8') as handle:
        assert sorted((r['song'], r['status']) for r in csv.DictReader(handle)) == [
            ('folder1/song.mp4', 'Completed'), ('folder2/song.mp4', 'Completed')]


def fake_k2(tmp_path, free=15800):
    binaries = tmp_path / 'bin'; binaries.mkdir()
    model = tmp_path / 'models'; model.mkdir(); (model/'K2-Horizon-7B-Q6_K.gguf').write_bytes(b'fake')
    def exe(name, contents):
        p = binaries/name; p.write_text('#!/usr/bin/env bash\n'+contents); p.chmod(0o755); return p
    exe('nvidia-smi', "printf '%s\\n' '00000000:01:00.0, GPU-first, 16300, 15900' '00000000:02:00.0, GPU-second, 16300, " + str(free) + "'\n")
    exe('sha256sum', 'cat >/dev/null; exit 0\n')
    exe('nproc', 'echo 8\n')
    server=exe('llama-server', '''if [[ ${1:-} == --help ]]; then
 echo '--fit-target --fit-ctx --reasoning-effort --no-kv-offload --log-disable --no-cache-prompt --cache-ram --no-slots'; exit 0
fi
printf 'VISIBLE=%s\\n' "$CUDA_VISIBLE_DEVICES"
printf '%s\\n' "$@"
''')
    env={**os.environ, 'PATH':str(binaries)+':'+os.environ['PATH'], 'UNIFIED_API_KEY':'fake-local-test-key',
         'K2_MODEL_DIR':str(model),'K2_LLAMA_SERVER':str(server),'K2_GPU_DEVICE':'1',
         'K2_GPU_RESERVE_MIB':'9500','K2_THREADS':'7','K2_CONTEXT':'40960'}
    return subprocess.run(['bash',str(ROOT/'unified/k2_start.sh')],env=env,capture_output=True,text=True,timeout=10)


def test_k2_uses_full_24_percent_fit_budget_without_old_margin(tmp_path):
    result=fake_k2(tmp_path)
    assert result.returncode==0, result.stderr
    args=result.stdout.splitlines()
    assert 'VISIBLE=GPU-second' in args
    assert args[args.index('--fit-target')+1]==str(15800-(32600*24//100))
    assert args[args.index('--threads')+1]=='8'
    assert args[args.index('--threads-batch')+1]=='8'
    assert args[args.index('--reasoning-effort')+1]=='high'
    assert args[args.index('--n-predict')+1]=='32768'
    assert '--log-disable' in args and '--no-cache-prompt' in args


def test_k2_does_not_silently_reduce_budget_when_busy(tmp_path):
    result=fake_k2(tmp_path, free=7500)
    assert result.returncode!=0
    assert 'VRAM' in result.stderr
    assert 'VISIBLE=' not in result.stdout
