import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from gpu_benchmark_monitor import snapshot,host_resources,container_resources


class MonitorTests(unittest.TestCase):
    def test_container_quota_and_interval_are_not_host_usage(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name,value in {'cpu.max':'200000 100000','cpu.stat':'usage_usec 4000000\n','memory.current':'1000','memory.max':'2000'}.items():
                (root/name).write_text(value)
            state,sample=container_resources(root,(1,1000000),now=3)
            self.assertEqual(state['cpu_capacity'],2)
            self.assertEqual(state['cpu_percent_of_capacity'],75)
            self.assertEqual(state['memory_limit_bytes'],2000)
            self.assertEqual(sample,(3,4000000))

    def test_interval_cpu_and_available_memory(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'stat').write_text('cpu 100 0 50 800 50 0 0 0\n')
            (root/'meminfo').write_text('MemTotal: 1000 kB\nMemAvailable: 250 kB\n')
            state,ticks=host_resources(root,(800,700),root)
            self.assertEqual(ticks,(1000,850))
            self.assertEqual(state['cpu_percent'],25.0)
            self.assertEqual(state['memory_used_percent'],75.0)
            self.assertGreater(state['disk_free_bytes'],0)

    def test_only_verified_publications_count_as_success(self):
        with tempfile.TemporaryDirectory() as folder:
            log=Path(folder)/'run.log'
            log.write_text('[CONVERT] a\n[DONE] render (12.5s)\n[UPLOAD] a\n[FAILED] a\n[COMPLETE + CLEANED] b\n[SKIP UPLOADED] c\n')
            with patch('gpu_benchmark_monitor.time.time',return_value=3600),patch('gpu_benchmark_monitor.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='GPU, 90, 5000, 24000')):
                s=snapshot(log,0)
            self.assertEqual(s['uploaded_verified'],1)
            self.assertEqual(s['failed'],1)
            self.assertEqual(s['verified_uploads_per_hour_in_measurement_window'],1)
            self.assertEqual(s['measurement_started'],0)
            self.assertEqual(s['stage_seconds'],{'render':[12.5]})

if __name__=='__main__':unittest.main()
