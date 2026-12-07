"""Choose an unused mapped HTTPS port inside the allocated Vast container."""
import os
from pathlib import Path
import socket

RUNTIME_PORT = Path(__file__).resolve().parents[1] / 'unified-runtime/https-port'
# Never replace SSH, common template services, or the private API backends.
RESERVED = {22, 80, 1111, 6006, 8080, 8081, 8090, 8384}


def available(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(('0.0.0.0', port))
            return True
        except OSError:
            return False


def choose_port(preferred, env=None, check=available):
    env = os.environ if env is None else env
    preferred = int(preferred)
    if not 1 <= preferred <= 65535 or preferred in RESERVED:
        raise ValueError('Choose a valid unused internal HTTPS port')
    mappings = {}
    for key, value in env.items():
        suffix = key.removeprefix('VAST_TCP_PORT_')
        if key.startswith('VAST_TCP_PORT_') and suffix.isdigit() and value.isdigit():
            internal, external = int(suffix), int(value)
            if 1 <= internal <= 65535 and 1 <= external <= 65535 and internal not in RESERVED:
                mappings[internal] = external
    if not mappings:
        if not check(preferred): raise RuntimeError('Configured HTTPS port is in use')
        return preferred
    candidates = sorted(mappings, key=lambda n: (n != preferred, mappings[n] != 443, n))
    for port in candidates:
        if port >= 1024 or port == 443 or port == preferred:
            if check(port): return port
    raise RuntimeError('No unused mapped HTTPS port; configure an unused port in Vast')


def load_runtime_port():
    if RUNTIME_PORT.is_file():
        os.environ.setdefault('UNIFIED_HTTPS_PORT', RUNTIME_PORT.read_text().strip())


if __name__ == '__main__':
    import sys
    print(choose_port(sys.argv[1]))
