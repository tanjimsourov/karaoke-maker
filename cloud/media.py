"""Measured EBU R128 mastering; never substitute a volume-only adjustment."""
import json
import math
import re
import subprocess
from pathlib import Path


def run(command):
    return subprocess.run(list(map(str, command)), check=True, capture_output=True, text=True)


def measure(path):
    result = run(['ffmpeg', '-hide_banner', '-nostdin', '-i', path, '-vn', '-af',
                  'loudnorm=I=-14:TP=-1:LRA=11:print_format=json', '-f', 'null', '-'])
    blocks = re.findall(r'\{[^{}]+\}', result.stderr, re.S)
    data = json.loads(blocks[-1])
    if not all(math.isfinite(float(data[k])) for k in ('input_i', 'input_tp', 'input_lra', 'input_thresh', 'target_offset')):
        raise ValueError('Silent/nonfinite audio cannot be normalized')
    return data


def master(source, destination):
    data = measure(source)
    filters = (f'loudnorm=I=-14:TP=-1:LRA=11:measured_I={data["input_i"]}:'
               f'measured_TP={data["input_tp"]}:measured_LRA={data["input_lra"]}:'
               f'measured_thresh={data["input_thresh"]}:offset={data["target_offset"]}:linear=true:print_format=json')
    run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', source, '-vn', '-af', filters,
         '-ar', '48000', '-c:a', 'pcm_s24le', destination])
    final = measure(destination)
    if abs(float(final['input_i']) + 14) > .6 or float(final['input_tp']) > -.9:
        raise ValueError('Mastering output outside loudness/true-peak tolerance')
    return {'loudness_lufs': float(final['input_i']), 'true_peak_dbtp': float(final['input_tp']),
            'target_lufs': -14, 'target_dbtp': -1, 'source_measurement': data}


def validate(path):
    run(['ffmpeg', '-v', 'error', '-xerror', '-nostdin', '-i', path, '-f', 'null', '-'])


def duration(path):
    return float(run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of',
                      'default=nw=1:nk=1', path]).stdout.strip())
