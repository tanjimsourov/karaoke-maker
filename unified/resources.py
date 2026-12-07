"""Resource budgets for the specific 32-vCPU/128.9-GB dual-GPU rental."""
from pathlib import Path
import os


def plan(cpus):
    cpus = sorted(set(cpus))
    if len(cpus) < 32:
        raise RuntimeError('The requested allocation needs at least 32 available logical CPUs')
    return {'k2': {'cpu': 7.68, 'memory': 30936000000, 'affinity': cpus[:8]},
            'karaoke': {'cpu': 23.36, 'memory': 94097000000, 'affinity': cpus[8:31]},
            'reserve': {'cpu': .96, 'memory': 3867000000, 'affinity': cpus[31:32]}}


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
