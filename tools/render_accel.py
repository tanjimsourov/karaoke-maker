"""Optional CUDA background decode/scale, independent of NVENC.

The existing subtitle/logo graph, audio timeline and H.264 encoder are retained.
No GPU path is trusted until a short real render succeeds. CPU remains available
if the rental does not expose CUDA video/filter support or memory headroom.
"""
from pathlib import Path
import os
import subprocess
import time


def gpu_headroom():
    """Nonblocking best-effort admission; never strand the CPU render slot."""
    try:
        threshold = int(os.getenv('KARAOKE_VIDEO_MIN_FREE_MIB', '3072'))
        raw = subprocess.check_output(['nvidia-smi', '--query-gpu=pci.bus_id,uuid,memory.free',
                                       '--format=csv,noheader,nounits'], text=True, timeout=5)
        rows = sorted(tuple(c.strip() for c in row.split(',')) for row in raw.splitlines() if row.strip())
        device = os.getenv('CUDA_VISIBLE_DEVICES', '0').split(',')[0]
        row = rows[int(device)] if device.isdigit() else next(r for r in rows if r[1] == device)
        return threshold >= 0 and int(row[2]) >= threshold
    except (OSError, ValueError, IndexError, StopIteration, subprocess.SubprocessError):
        return False


def video_info(source):
    """Only use the hybrid path for ordinary 8-bit 4:2:0 video."""
    try:
        import av
        with av.open(str(source)) as media:
            v = media.streams.video[0]
            fmt = v.codec_context.format
            if fmt is None or fmt.name not in ('yuv420p', 'nv12') or v.metadata.get('rotate'):
                return None
            # Keep the software path for rotated, HDR and unusual formats.
            return v.width, v.height
    except Exception:
        return None


def candidates(command, width, height, source_size):
    """Rewrite only the original background's scale, never lyric/audio filters."""
    graph_index = command.index('-filter_complex') + 1
    graph = command[graph_index]
    first, sep, rest = graph.partition(';')
    scale = f'scale={width}:{height}:force_original_aspect_ratio=increase'
    if not first.startswith('[0:v]') or scale not in first or source_size is None:
        return []
    upload = 'format=yuv420p,hwupload_cuda=device=0,'
    resize = (f'scale_cuda=w={width}:h={height}:force_original_aspect_ratio=increase:'
              'force_divisible_by=2:interp_algo=bicubic:format=yuv420p,hwdownload,format=yuv420p')
    input_index = command.index('-i')
    # Input-side hardware options must precede -i, never the logo/audio inputs.
    direct = list(command)
    prefix, tail = first.split(scale, 1)
    choices = []
    # When there are no CPU branding filters before scale, avoid the round-trip:
    # decode -> CUDA scale -> download -> original software FPS/crop/overlays.
    if prefix.startswith('[0:v]fps=') and prefix.count(',') == 1:
        fps = prefix[len('[0:v]'):-1]
        direct[graph_index] = '[0:v]' + resize + ',' + fps + tail + sep + rest
        direct[input_index:input_index] = ['-hwaccel', 'cuda', '-hwaccel_device', '0', '-hwaccel_output_format', 'cuda']
        choices.append(('nvdec+cuda-scale', direct))
    # Decode independently; the original software graph downloads NVDEC output.
    decode = list(command)
    decode[graph_index] = '[0:v]hwdownload,format=nv12,format=yuv420p,' + graph[len('[0:v]'):]
    decode[input_index:input_index] = ['-hwaccel', 'cuda', '-hwaccel_device', '0', '-hwaccel_output_format', 'cuda']
    choices.append(('nvdec', decode))
    # CUDA compute filters can work even when both codec driver libraries are absent.
    # No point copying 1080p pixels to CUDA for an identity scale.
    if tuple(source_size) != (width, height):
        hybrid = list(command)
        hybrid[graph_index] = first.replace(scale, upload + resize, 1) + sep + rest
        choices.append(('cuda-scale', hybrid))
    return choices


def probe(command, cwd):
    """Exercise the actual graph, encoder and driver for a bounded short sample."""
    trial = list(command[:-1])
    # Output-side trimming must not cause a long probe for an excerpt.
    if '-ss' in trial:
        i = len(trial) - 1 - trial[::-1].index('-ss')
        del trial[i:i+2]
    i = len(trial) - 1 - trial[::-1].index('-t')
    trial[i+1] = '0.4'
    if '-movflags' in trial:
        i = trial.index('-movflags'); del trial[i:i+2]
    trial[1:1] = ['-v', 'error', '-nostdin', '-xerror']
    trial += ['-frames:v', '8', '-f', 'null', '-']
    try:
        result = subprocess.run(trial, cwd=cwd, capture_output=True, timeout=30)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def render(command, staged, cwd, *, background, width, height, video):
    """Run a probed hybrid graph or the original full-quality CPU graph.

    The caller still validates size, duration and complete decode before publish.
    A failed attempt never becomes a deliverable or destroys the original source.
    """
    mode = os.getenv('KARAOKE_VIDEO_ACCEL', 'off')
    if mode not in ('off', 'auto'):
        raise ValueError('KARAOKE_VIDEO_ACCEL must be off or auto')
    staged = Path(staged)
    started = time.monotonic()
    if mode == 'auto' and video and gpu_headroom():
        for backend, trial in candidates(command, width, height, video_info(background)):
            if not probe(trial, cwd):
                print(f'[VIDEO ACCEL] {backend} probe unavailable', flush=True)
                continue
            print(f'[VIDEO ACCEL] {backend}; original subtitle/audio graph retained', flush=True)
            try:
                subprocess.run(trial, cwd=cwd, check=True)
            except subprocess.CalledProcessError:
                staged.unlink(missing_ok=True)
                print('[VIDEO ACCEL] Hardware render failed; retrying original software filters', flush=True)
                break
            print(f'[VIDEO ACCEL] completed {backend} in {time.monotonic()-started:.1f}s', flush=True)
            return backend
    print('[VIDEO ACCEL] software decode/filters; encoder selection unchanged', flush=True)
    subprocess.run(command, cwd=cwd, check=True)
    return 'software'
