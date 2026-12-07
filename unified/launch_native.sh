#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p unified-runtime
chmod 700 unified-runtime
[[ -f .env.unified.secret ]] || { echo 'Private API key file missing' >&2; exit 1; }
if [[ -f unified-runtime/supervisor.pid ]] && kill -0 "$(cat unified-runtime/supervisor.pid)" 2>/dev/null; then
  echo 'Supervisor already running'; exit 0
fi
umask 077
# A separate session prevents Ctrl+C in the readiness checker from stopping
# the supervisor. No service stdout/stderr is retained.
python3 - <<'LAUNCH'
import subprocess, sys
from pathlib import Path
p = subprocess.Popen([sys.executable, '-m', 'unified.supervise'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
Path('unified-runtime/supervisor.pid').write_text(str(p.pid)+'\n')
LAUNCH
sleep 1
kill -0 "$(cat unified-runtime/supervisor.pid)" 2>/dev/null || { echo 'Supervisor failed; check prerequisites and readiness' >&2; exit 1; }
