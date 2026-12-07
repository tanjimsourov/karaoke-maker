"""No media/model downloads: persistence and retry regression checks."""
import sys
from pathlib import Path
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import batch

class StageRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = batch.connect(Path(self.temp.name)/'progress.db')
    def tearDown(self):
        self.db.close()
        self.temp.cleanup()
    def test_partial_retries_then_complete_is_cached(self):
        batch.run_stage(self.db,'a','visual','s',lambda:{'status':'partial'})
        result=batch.run_stage(self.db,'a','visual','s',lambda:{'status':'complete'})
        self.assertEqual(result['attempts'],2)
        def forbidden(): raise AssertionError('Completed stage must not rerun')
        result=batch.run_stage(self.db,'a','visual','s',forbidden)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(result['attempts'],2)
    def test_failure_is_bounded_and_explicit_retry_recovers(self):
        def fail(): raise RuntimeError('fixture failure')
        for _ in range(5): result=batch.run_stage(self.db,'a','visual','s',fail,max_attempts=2)
        self.assertEqual(result['attempts'],2)
        self.assertEqual(result['status'],'error')
        result=batch.run_stage(self.db,'a','visual','s',lambda:{'status':'complete'},max_attempts=2,retry_errors=True)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(result['attempts'],3)
    def test_changed_signature_does_not_reuse_success(self):
        batch.run_stage(self.db,'a','visual','old',lambda:{'status':'complete'})
        result=batch.run_stage(self.db,'a','visual','new',lambda:{'status':'partial'})
        self.assertEqual(result['status'],'partial')
        self.assertEqual(result['attempts'],1)

if __name__=='__main__': unittest.main()
