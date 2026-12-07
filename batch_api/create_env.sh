#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -f .env.batch-api ]]; then
  umask 077
  token=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
  cat > .env.batch-api <<EOF
BATCH_API_TOKEN=$token
BATCH_GPU_DEVICES=${BATCH_GPU_DEVICES:-0,1}
BATCH_WORKERS_PER_GPU=${BATCH_WORKERS_PER_GPU:-10}
KARAOKE_SERVER_THREADS=${KARAOKE_SERVER_THREADS:-1}
BATCH_MAX_UPLOAD_BYTES=4294967296
BATCH_MAX_FILES=20
BATCH_MIN_FREE_BYTES=21474836480
BATCH_RETENTION_SECONDS=604800
CLOUD_ENCODER=h264_nvenc
EOF
fi
chmod 600 .env.batch-api
# Explicitly upgrade an existing config, preserving the token and other settings.
if [[ ${1:-} == --max-throughput ]]; then
  python3 - <<'PY'
from pathlib import Path
import os, tempfile
p=Path('.env.batch-api')
updates={'BATCH_GPU_DEVICES':'0,1','BATCH_WORKERS_PER_GPU':'10',
         'KARAOKE_SERVER_THREADS':'1','BATCH_MAX_FILES':'20','CLOUD_ENCODER':'h264_nvenc'}
lines=[]
for line in p.read_text(encoding='utf-8').splitlines():
    key=line.partition('=')[0].strip()
    if key.startswith('export '):key=key[7:].strip()
    if key not in updates:lines.append(line)
lines.extend(f'{key}={value}' for key,value in updates.items())
fd,name=tempfile.mkstemp(prefix='.env.batch-api.',dir=p.parent)
try:
    with os.fdopen(fd,'w',encoding='utf-8') as handle:
        handle.write('\n'.join(lines)+'\n'); handle.flush(); os.fsync(handle.fileno())
    os.chmod(name,0o600); os.replace(name,p)
finally:
    if os.path.exists(name):os.unlink(name)
print('Configured 2 GPUs, 20 workers, mandatory NVENC; existing token preserved.')
PY
fi
