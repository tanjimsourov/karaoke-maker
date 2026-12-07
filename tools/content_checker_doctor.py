"""Read-only deployment preflight; --load-models exercises actual model loading."""
import argparse
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys
from check_content import config, identity, DEFAULT_CONFIG

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--load-models', action='store_true')
    args = parser.parse_args()
    errors, versions = [], {}
    cfg = config(args.config)
    for name in ('numpy', 'opencv-python-headless', 'openpyxl', 'transformers', 'torch', 'nudenet', 'onnxruntime-gpu'):
        try: versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError: errors.append('Missing dependency: ' + name)
    for name in ('ffmpeg', cfg.get('ffprobe', 'ffprobe')):
        try: subprocess.run([name, '-version'], check=True, capture_output=True, timeout=30)
        except Exception as exc: errors.append(str(exc))
    try:
        import torch
        if any(g.get('enabled', True) and str(g.get('device','')).startswith('cuda') for g in (cfg['visual']['nudenet'],cfg['visual']['violence'])):
            if not torch.cuda.is_available(): errors.append('CUDA unavailable')
        if cfg['visual']['violence'].get('enabled', True) and cfg['visual']['violence'].get('backend') == 'transformers_qwen':
            if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported(): errors.append('Qwen configuration requires a BF16-capable CUDA GPU')
    except Exception as exc: errors.append(str(exc))
    try: signature = identity(cfg)
    except Exception as exc: errors.append(str(exc)); signature = None
    if args.load_models and not errors:
        try:
            from content_checker.visual import VisualAnalyzer
            VisualAnalyzer(cfg)
        except Exception as exc: errors.append(str(exc))
    print(json.dumps({'ready':not errors, 'errors':errors, 'dependencies':versions, 'signature':signature}, indent=2))
    return 1 if errors else 0

if __name__ == '__main__': raise SystemExit(main())
