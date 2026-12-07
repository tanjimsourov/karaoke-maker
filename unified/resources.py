"""Workload budgets; retain dual-GPU defaults, support explicit smaller rentals."""
from pathlib import Path
import os
import math


def plan(cpus):
    cpus = sorted(set(cpus))
    cpu = float(os.environ.get('UNIFIED_CPU_BUDGET', '32'))
    ram = int(os.environ.get('UNIFIED_RAM_BYTES', '128900000000'))
    if not math.isfinite(cpu) or cpu < 3 or ram < 8_000_000_000 or len(cpus)<3:
        raise RuntimeError('Invalid or insufficient CPU/RAM budget')
    # Explicit budgets are conservative configured ceilings, not host-wide totals.
    cpu = min(cpu, len(cpus))
    k2_n = max(1, math.ceil(cpu*.24))
    karaoke_n = max(1, round(cpu*.73))
    # Reserve a CPU where enough affinity IDs exist; avoid overlapping workloads.
    k2_n = min(k2_n, len(cpus)-2)
    karaoke_n = min(karaoke_n, len(cpus)-k2_n-1)
    return {'k2': {'cpu': round(cpu*.24, 6), 'memory': ram*24//100, 'affinity': cpus[:k2_n]},
            'karaoke': {'cpu': round(cpu*.73, 6), 'memory': ram*73//100, 'affinity': cpus[k2_n:k2_n+karaoke_n]},
            'reserve': {'cpu': round(cpu*.03, 6), 'memory': ram*3//100, 'affinity': cpus[k2_n+karaoke_n:k2_n+karaoke_n+1]}}


def child_cgroups(budgets):
    """Only use delegated cgroup v2 controllers; fail transparently to affinity.

    Never modify the parent allocation or try to bypass the host's restrictions.
    Returns paths only if both CPU and memory controllers can be applied.
    """
    root = Path('/sys/fs/cgroup')
    if not (root/'cgroup.controllers').is_file():
        return {}
    # Container mounts normally expose the current cgroup as the root.
    created = []
    try:
        rel = next(line.split(':',2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
        actual = root / rel.lstrip('/')
        if (actual/'cgroup.controllers').is_file(): root = actual
        enabled = (root/'cgroup.subtree_control').read_text().split()
        # Do not move processes or enable controllers at the provider boundary.
        if not {'cpu','memory'} <= set(enabled): return {}
        for name in ('k2','karaoke'):
            path = root / ('unified-ai-'+name)
            path.mkdir(exist_ok=True); created.append(path)
            if (path/'cgroup.procs').read_text().strip(): raise RuntimeError('Existing workload cgroup is occupied')
            (path/'cpu.max').write_text(f"{round(budgets[name]['cpu']*100000)} 100000")
            (path/'memory.max').write_text(str(budgets[name]['memory']))
        return {name: root/('unified-ai-'+name) for name in ('k2','karaoke')}
    except (OSError, RuntimeError, StopIteration):
        for path in created:
            try: path.rmdir()
            except OSError: pass
        return {}
