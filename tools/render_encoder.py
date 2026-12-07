"""Probe actual hardware encoding instead of relying on the encoder list."""
from functools import lru_cache
import subprocess

@lru_cache(maxsize=4)
def resolve_encoder(requested, ffmpeg):
    if requested in ('libx264','h264_nvenc'):return requested
    if requested!='auto':raise ValueError('Encoder must be auto, libx264 or h264_nvenc')
    result=subprocess.run([str(ffmpeg),'-v','error','-f','lavfi','-i',
        'color=size=320x180:rate=25','-t','0.2','-c:v','h264_nvenc','-f','null','-'],
        capture_output=True,timeout=30)
    encoder='h264_nvenc' if result.returncode==0 else 'libx264'
    if result.returncode != 0:
        reason = getattr(result, 'stderr', b'') or b''
        if isinstance(reason, bytes):
            reason = reason.decode('utf-8', errors='replace')
        print('[ENCODER] NVENC unavailable: ' + reason.strip()[-1200:], flush=True)
    print('[ENCODER] Actual probe selected '+encoder,flush=True)
    return encoder
