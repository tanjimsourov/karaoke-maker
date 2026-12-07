"""Append real stage timings, including failures and cache-return invocations."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
import os
import time
import gc
import sys

@contextmanager
def measure(folder, stage):
    started=time.perf_counter()
    outcome='completed'
    try:
        yield
    except BaseException:
        outcome='interrupted_or_failed'
        raise
    finally:
        folder.mkdir(parents=True,exist_ok=True)
        row={'stage':stage,'wall_seconds':time.perf_counter()-started,
             'finished_utc':datetime.now(timezone.utc).isoformat(),'outcome':outcome,
             'pid':os.getpid(),'resident_models_enabled':os.environ.get('KARAOKE_KEEP_MODELS')=='1',
             'note':'Includes cache validation; a fast call is not evidence of fresh inference.'}
        with (folder/'stage-metrics.jsonl').open('a',encoding='utf-8') as f:
            f.write(json.dumps(row)+'\n')

def call(folder,stage,fn,*args,**kwargs):
    started=time.perf_counter()
    print(f'[START] {stage}',flush=True)
    try:
        separate_render = stage == 'render' and bool(os.environ.get('KARAOKE_CLOUD_RENDER_SLOTS'))
        slots=os.environ.get('KARAOKE_CLOUD_RENDER_SLOTS' if separate_render else 'KARAOKE_CLOUD_GPU_SLOTS')
        # Current branding OCR uses CPU ONNX Runtime and its own OCR pool.
        # Do not reserve scarce CUDA slots for CPU decoding, masks or OCR.
        gpu_stage = stage in ('separation','audio_screening','transcription_or_import','alignment','content_screening','delivery_verification')
        gpu_stage = gpu_stage or (stage == 'render' and os.environ.get('KARAOKE_GUARD_GPU_RENDER')=='1')
        # Server screening acquires the same pool around actual detector invocations
        # only, after obtaining its exclusive scanner lock. Do not reserve a
        # GPU slot for lock wait or CPU remediation.
        if stage == 'content_screening' and os.environ.get('KARAOKE_SERVER_CONCURRENT')=='1':
            gpu_stage = False
        cpu_render = separate_render and os.environ.get('CLOUD_ENCODER')=='libx264'
        guarded=bool(slots and (cpu_render or (os.environ.get('KARAOKE_DEVICE')=='cuda' and gpu_stage)))
        if guarded:
            from model_queue import resource_slots
            pool=os.environ.get('KARAOKE_CLOUD_RENDER_POOL','cloud-gpu-render') if separate_render else os.environ.get('KARAOKE_CLOUD_GPU_POOL','cloud-gpu-stage')
            gate=resource_slots(pool,slots=int(slots))
        else:gate=nullcontext()
        with measure(folder,stage),gate:
            if guarded and not cpu_render:gpu_memory_admission(render=separate_render)
            try:result=fn(*args,**kwargs)
            finally:
                if guarded and not cpu_render:
                    gc.collect()
                    torch=sys.modules.get('torch')
                    if torch is not None and torch.cuda.is_initialized():torch.cuda.empty_cache()
    except BaseException as exc:
        print(f'[STOP] {stage}: {exc}',flush=True)
        raise
    print(f'[DONE] {stage} ({time.perf_counter()-started:.1f}s)',flush=True)
    return result


# These stages report quality, rather than create an artifact required to render.
# Required separation, source screening, alignment and final integrity are never skipped.
OPTIONAL_STAGES = frozenset({'timing_validation','screen_timing_validation','audio_comparison',
                             'output_branding_verification','delivery_verification'})


def optional_call(folder, stage, fn, *args, enabled=False, **kwargs):
    try:
        return call(folder, stage, fn, *args, **kwargs)
    except Exception as exc:
        if not enabled or stage not in OPTIONAL_STAGES:
            raise
        # Explicit branding detections are not operational failures. Retain the
        # original content/branding policy; do not bypass it by pretending a scan passed.
        if stage == 'output_branding_verification' and (type(exc).__name__ in {'BrandingDetected','ReviewRequired'}):
            raise
        row={'stage':stage,'error':str(exc)[:2000],'type':type(exc).__name__,'action':'continued_with_warning'}
        with (folder/'skipped-stages.jsonl').open('a',encoding='utf-8') as f:
            f.write(json.dumps(row,ensure_ascii=False)+'\n')
        print(f'[WARNING] Optional stage {stage} failed; continuing: {exc}',flush=True)
        return None


def gpu_memory_admission(*, render=False, min_free_mib=None):
    """Wait for memory headroom before launching a heavy CUDA stage.

    CUDA_VISIBLE_DEVICES uses PCI order in API workers. This is an admission
    check, not a hardware-enforced quota; allocation sizes can still vary.
    """
    import subprocess
    threshold=int(os.getenv('KARAOKE_RENDER_MIN_FREE_MIB' if render else 'KARAOKE_GPU_MIN_FREE_MIB','0'))
    if min_free_mib is not None: threshold=max(threshold,int(min_free_mib))
    if not threshold:return
    device=os.environ.get('CUDA_VISIBLE_DEVICES','').split(',')[0]
    deadline=time.monotonic()+int(os.getenv('KARAOKE_GPU_WAIT_SECONDS','120'))
    while True:
        raw=subprocess.check_output(['nvidia-smi','--query-gpu=pci.bus_id,uuid,memory.free','--format=csv,noheader,nounits'],text=True,timeout=10)
        rows=sorted([tuple(c.strip() for c in row.split(',')) for row in raw.splitlines() if row.strip()])
        matching=rows[int(device)] if device.isdigit() else next(row for row in rows if row[1]==device)
        if int(matching[2])>=threshold:return
        if time.monotonic()>=deadline:raise RuntimeError('GPU memory admission timeout')
        time.sleep(2)
