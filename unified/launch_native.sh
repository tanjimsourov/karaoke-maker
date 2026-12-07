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
nohup python3 -m unified.supervise > /dev/null 2>&1 < /dev/null &
printf '%s\n' "$!" > unified-runtime/supervisor.pid
sleep 1
kill -0 "$(cat unified-runtime/supervisor.pid)" 2>/dev/null || { echo 'Supervisor failed; check prerequisites and readiness' >&2; exit 1; }
