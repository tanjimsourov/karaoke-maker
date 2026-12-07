"""Obscure sampled flagged intervals without changing the audio timeline."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess

def windows(report):
    if report.get('status')!='complete':raise ValueError('Incomplete screening')
    duration=float(report['duration_seconds'])
    if not math.isfinite(duration) or duration<=0:raise ValueError('Invalid duration')
    ranges=[]
    for hit in report.get('findings',[]):
        t=float(hit['timestamp_s'])
        if not math.isfinite(t) or not 0<=t<=duration:raise ValueError('Invalid finding timestamp')
        # Include surrounding unsampled frames on either side of a finding.
        ranges.append((max(0,t-4),min(duration,t+4)))
    merged=[]
    for start,end in sorted(ranges):
        if merged and start<=merged[-1][1]:merged[-1]=(merged[-1][0],max(end,merged[-1][1]))
        else:merged.append((start,end))
    return merged

def create(source,report,radius=40):
    from project_runtime import FFMPEG, ffmpeg_thread_args
    ranges=windows(report)
    if type(radius) is not int or not 1<=radius<=128:raise ValueError('Invalid blur radius')
    if not ranges:raise ValueError('No intervals to obscure')
    source=Path(source)
    token=hashlib.sha256(json.dumps([report.get('source_sha256'),ranges,'blur-v2',radius]).encode()).hexdigest()[:16]
    folder=source.parent/'content-cleaned';folder.mkdir(exist_ok=True)
    output=folder/(token+'.mp4')
    if output.exists():
        try:
            subprocess.run([str(FFMPEG),'-v','error','-xerror','-i',str(output),'-f','null','-'],check=True)
        except subprocess.CalledProcessError:
            # Keep the invalid cache until a verified replacement is ready.
            pass
        else:
            return output
    staged=folder/(token+'.partial.mp4')
    enabled='+'.join(f'between(t,{a:.6f},{b:.6f})' for a,b in ranges)
    from render_encoder import resolve_encoder
    encoder=resolve_encoder(os.environ.get('CLOUD_ENCODER','libx264'),str(FFMPEG))
    encoding=['-c:v',encoder,'-preset','p4' if encoder=='h264_nvenc' else 'veryfast']
    subprocess.run([str(FFMPEG),'-y','-i',str(source),'-map','0:v:0','-an',
        '-vf',f"boxblur=luma_radius='min({radius},min(w,h)/2)':luma_power=3:chroma_radius='min({radius},min(cw,ch)/2)':chroma_power=3:enable='{enabled}'",*encoding,*ffmpeg_thread_args(),'-pix_fmt','yuv420p',str(staged)],check=True)
    subprocess.run([str(FFMPEG),'-v','error','-xerror','-i',str(staged),'-f','null','-'],check=True)
    staged.replace(output)
    return output


def create_neutral(source, report):
    """Generate an entirely new, dark background with no source video/audio."""
    from project_runtime import FFMPEG, ffmpeg_thread_args
    if report.get('status') != 'complete' or report.get('review') == 'rejected':
        raise ValueError('Only complete, non-rejected scans can be remediated')
    duration = float(report['duration_seconds'])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('Invalid duration')
    source = Path(source)
    token = hashlib.sha256(json.dumps([report.get('source_sha256'),duration,'neutral-v1']).encode()).hexdigest()[:16]
    folder = source.parent/'content-cleaned'
    folder.mkdir(exist_ok=True)
    output = folder/(token+'-neutral.mp4')
    staged = folder/(token+'-neutral.partial.mp4')
    # Always generate from a synthetic input, never use cached source pixels.
    # Round up to a whole 24-fps frame so the visual spans the audio timeline.
    frames = math.ceil(duration*24)
    try:
        subprocess.run([str(FFMPEG),'-v','error','-nostdin','-y','-f','lavfi','-i',
            'color=c=0x101010:s=1920x1080:r=24','-frames:v',str(frames),'-an',
            '-c:v','libx264','-preset','superfast',*ffmpeg_thread_args(),
            '-pix_fmt','yuv420p',str(staged)],check=True)
        subprocess.run([str(FFMPEG),'-v','error','-xerror','-nostdin','-i',str(staged),
            '-map','0:v:0','-f','null','-'],check=True)
        staged.replace(output)
    finally:
        staged.unlink(missing_ok=True)
    return output
