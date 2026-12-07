"""Read-only benchmark telemetry; never starts/restarts workers or rents hardware."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time


def host_resources(proc=Path('/proc'), previous=None, disk=Path('/workspace')):
    """Linux host telemetry. CPU percent is an interval measurement, not load average."""
    result={'cpu_percent':None,'logical_cpus':os.cpu_count()}
    counters=None
    try:
        ticks=list(map(int,(proc/'stat').read_text().splitlines()[0].split()[1:9]))
        counters=(sum(ticks),ticks[3]+ticks[4])
        if previous and counters[0]>previous[0]:
            result['cpu_percent']=round(100*(1-(counters[1]-previous[1])/(counters[0]-previous[0])),1)
        memory={line.split(':')[0]:int(line.split()[1])*1024 for line in (proc/'meminfo').read_text().splitlines()}
        result.update(memory_total_bytes=memory['MemTotal'],memory_available_bytes=memory['MemAvailable'])
        result['memory_used_percent']=round(100*(1-memory['MemAvailable']/memory['MemTotal']),1)
    except (OSError,ValueError,KeyError,IndexError):
        pass
    try:
        usage=shutil.disk_usage(disk)
        result.update(disk_free_bytes=usage.free,disk_total_bytes=usage.total)
    except OSError:
        pass
    return result,counters


def container_resources(root=Path('/sys/fs/cgroup'), previous=None, now=None):
    """Cgroup v2 usage, separate from shared host metrics and advertised rental RAM."""
    now=time.monotonic() if now is None else now
    state={}
    sample=None
    try:
        quota,period=(root/'cpu.max').read_text().split()
        cpus=len(os.sched_getaffinity(0)) if hasattr(os,'sched_getaffinity') else os.cpu_count()
        if quota!='max':cpus=min(cpus,int(quota)/int(period))
        usage=dict(line.split() for line in (root/'cpu.stat').read_text().splitlines())
        sample=(now,int(usage['usage_usec']))
        state['cpu_capacity']=cpus
        if previous and now>previous[0] and sample[1]>=previous[1]:
            state['cpu_percent_of_capacity']=round((sample[1]-previous[1])/1e6/(now-previous[0])/cpus*100,1)
        state['memory_current_bytes']=int((root/'memory.current').read_text())
        limit=(root/'memory.max').read_text().strip()
        state['memory_limit_bytes']=None if limit=='max' else int(limit)
    except (OSError,ValueError,KeyError,ZeroDivisionError):
        pass
    return state,sample


def snapshot(log,started):
    text=log.read_text(encoding='utf-8',errors='replace') if log.exists() else ''
    completed=text.count('[COMPLETE + CLEANED]')
    elapsed=max(0,time.time()-started)
    stages={}
    for name,seconds in re.findall(r'\[DONE\] ([\w_]+) \(([\d.]+)s\)',text):
        stages.setdefault(name,[]).append(float(seconds))
    try:
        gpu=subprocess.run(['nvidia-smi','--query-gpu=name,utilization.gpu,memory.used,memory.total','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=10)
        gpu=gpu.stdout.strip() if gpu.returncode==0 else 'unavailable'
    except (OSError,subprocess.TimeoutExpired):gpu='unavailable'
    return {'updated':time.time(),'elapsed_seconds':round(elapsed,1),'downloaded':text.count('[DOWNLOAD]'),
            'conversion_started':text.count('[CONVERT]'),'uploaded_verified':completed,
            'failed':text.count('[FAILED]'),'skipped_verified':text.count('[SKIP UPLOADED]'),
            'normalized_preferred':text.count('[PREFER NORMALIZED]'),
            'measurement_started':started,
            'verified_uploads_per_hour_in_measurement_window':round(completed*3600/elapsed,2) if elapsed else 0,
            'stage_seconds':stages,'gpu':gpu,
            'log_age_seconds':round(time.time()-log.stat().st_mtime,1) if log.exists() else None}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--log',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--started',type=float,default=time.time());p.add_argument('--seconds',type=int,default=7200)
    p.add_argument('--interval',type=int,default=30)
    a=p.parse_args();a.output.parent.mkdir(parents=True,exist_ok=True)
    deadline=time.time()+a.seconds
    previous=None
    previous_container=None
    while True:
        state=snapshot(a.log,a.started)
        state['host_resources'],previous=host_resources(previous=previous,disk=a.log.parent)
        state['container_resources'],previous_container=container_resources(previous=previous_container)
        tmp=a.output.with_suffix('.tmp');tmp.write_text(json.dumps(state,indent=2),encoding='utf-8');tmp.replace(a.output)
        print(json.dumps({k:v for k,v in state.items() if k!='stage_seconds'}),flush=True)
        if time.time()>=deadline:break
        time.sleep(max(1,a.interval))

if __name__=='__main__':main()
