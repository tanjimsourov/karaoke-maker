"""Native Vast runtime: isolated process groups, restart with backoff, shared auth.

No nested Docker. CPU/memory quotas require delegated writable cgroups; otherwise
CPU affinity and thread limits are best effort. The parent rental limit is unchanged.
"""
from pathlib import Path
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from unified.resources import plan, child_cgroups
from unified.ports import load_runtime_port

ROOT=Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'unified-runtime'
stop=False


def stopping(*_):
    global stop
    stop=True


def load_env(path):
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.startswith('#'): continue
        k,sep,v=line.partition('=')
        if not sep or not k.replace('_','').isalnum(): raise ValueError('Invalid environment entry')
        os.environ.setdefault(k,v)


def ready(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=2) as r: return r.status==200
    except OSError:return False


def main():
    RUNTIME.mkdir(exist_ok=True,mode=0o700)
    lock=(RUNTIME/'supervisor.lock').open('a+')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    load_runtime_port()
    load_env(ROOT/'.env.unified');load_env(ROOT/'.env.unified.secret')
    token=os.environ['UNIFIED_API_KEY'];os.environ['BATCH_API_TOKEN']=token
    os.environ.update(BATCH_ENV_INJECTED='1',BATCH_API_HOST='127.0.0.1',BATCH_API_PORT='8081',K2_HOST='127.0.0.1',K2_PORT='8090')
    budgets=plan(os.sched_getaffinity(0));groups=child_cgroups(budgets)
    # Bind only the supervisor/gateway to the reserved logical CPU. Child
    # processes are re-affinitized to their workload's CPU set before exec.
    os.sched_setaffinity(0,budgets['reserve']['affinity'])
    report={'budgets':budgets,'hard_cpu_ram_caps':len(groups)==2,'gpu_caps':'best_effort_only'}
    (RUNTIME/'resource-plan.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report),flush=True)
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,stopping)
    cmds={'k2':['bash','unified/k2_start.sh'],'karaoke':['bash','batch_api/start.sh'],'gateway':[sys.executable,'-m','unified.gateway']}
    services={};next_try={};fails={};startup=time.monotonic()
    def launch(name):
        aff=budgets.get(name,budgets['reserve'])['affinity']
        env={**os.environ}
        if name=='karaoke':env['BATCH_PREPARE_MODELS']='1'
        def setup():
            os.sched_setaffinity(0,aff)
            if name in groups:(groups[name]/'cgroup.procs').write_text(str(os.getpid()))
        # Request-related stdout/stderr are not retained. Job-local files
        # remain governed by the batch API delivery/acknowledgement contract.
        return subprocess.Popen(cmds[name],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True,preexec_fn=setup)
    try:
        while not stop:
            for name in ('gateway','k2','karaoke'):
                p=services.get(name)
                if p is not None and p.poll() is None:continue
                if p is not None:
                    # Stop any descendants from a crashed service before restart.
                    try:os.killpg(p.pid,signal.SIGTERM)
                    except ProcessLookupError:pass
                    print(name,'exited',p.returncode,flush=True);services.pop(name)
                    fails[name]=fails.get(name,0)+1;next_try[name]=time.monotonic()+min(60,2**min(fails[name],6))
                if time.monotonic()<next_try.get(name,0):continue
                # Start K2 first so the VRAM fit estimate reserves karaoke room.
                if name=='karaoke' and not ready(8090) and time.monotonic()-startup<300:continue
                services[name]=launch(name)
            time.sleep(1)
    finally:
        for p in services.values():
            try:os.killpg(p.pid,signal.SIGTERM)
            except ProcessLookupError:pass
        deadline=time.monotonic()+65
        for p in services.values():
            try:p.wait(timeout=max(0,deadline-time.monotonic()))
            except subprocess.TimeoutExpired:
                try:os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                p.wait()

if __name__=='__main__':main()
