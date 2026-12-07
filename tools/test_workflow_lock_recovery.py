import os
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch
import workflow


class LockRecoveryTests(unittest.TestCase):
    def test_real_crashed_worker_can_be_resumed(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(workflow,'ROOT',Path(folder)):
            code="import os,sys\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport workflow\nworkflow.ROOT=Path(sys.argv[2])\nwith workflow.lock(workflow.ROOT/'job'):\n os._exit(0)\n"
            child=subprocess.run([sys.executable,'-c',code,str(Path(__file__).parent.resolve()),folder],capture_output=True,text=True)
            self.assertEqual(child.returncode,0,child.stderr)
            job=Path(folder)/'job'
            self.assertIs(workflow.process_alive(int((job/'running.lock').read_text())),False)
            with workflow.lock(job):self.assertEqual((job/'running.lock').read_text(),str(os.getpid()))
            self.assertFalse((job/'running.lock').exists())

    def test_current_process_is_alive_without_signalling_on_windows(self):
        self.assertIs(workflow.process_alive(os.getpid()),True)

    def test_dead_pid_marker_is_recovered(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(workflow,'ROOT',Path(folder)),patch.object(workflow,'process_alive',return_value=False):
            job=Path(folder)/'job';job.mkdir();marker=job/'running.lock';marker.write_text('123456')
            with workflow.lock(job):self.assertEqual(marker.read_text(),str(os.getpid()))
            self.assertFalse(marker.exists())

    def test_live_or_unverifiable_marker_is_preserved(self):
        for state in (True,None):
            with tempfile.TemporaryDirectory() as folder,patch.object(workflow,'ROOT',Path(folder)),patch.object(workflow,'process_alive',return_value=state):
                job=Path(folder)/'job';job.mkdir();marker=job/'running.lock';marker.write_text('123456')
                with self.assertRaisesRegex(ValueError,'locked'):
                    with workflow.lock(job):pass
                self.assertEqual(marker.read_text(),'123456')

if __name__=='__main__':unittest.main()
