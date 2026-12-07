import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from contextlib import nullcontext
from types import SimpleNamespace
from content_blur import windows

class BlurTests(unittest.TestCase):
    def test_corrupt_cached_blur_is_rebuilt_before_reuse(self):
        import hashlib
        import subprocess
        from content_blur import create
        report={'status':'complete','duration_seconds':20,'source_sha256':'original',
                'findings':[{'timestamp_s':3}]}
        token=hashlib.sha256(json.dumps(['original',windows(report),'blur-v2',40]).encode()).hexdigest()[:16]
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'source.mp4'
            folder=Path(directory)/'content-cleaned'
            folder.mkdir()
            output=folder/(token+'.mp4')
            output.write_bytes(b'broken')
            calls=[]
            def run(command,**kwargs):
                calls.append(command)
                if len(calls)==1:
                    raise subprocess.CalledProcessError(1,command)
                if '-y' in command:
                    Path(command[-1]).write_bytes(b'rebuilt')
                return SimpleNamespace(returncode=0)
            with patch('content_blur.subprocess.run',side_effect=run),patch('render_encoder.resolve_encoder',return_value='libx264'):
                self.assertEqual(create(source,report),output)
            self.assertEqual(output.read_bytes(),b'rebuilt')
            self.assertEqual(len(calls),3)

    def test_merge_and_clip_intervals(self):
        self.assertEqual(windows({'status':'complete','duration_seconds':20,
            'findings':[{'timestamp_s':1},{'timestamp_s':5},{'timestamp_s':19}]}),[(0,9),(15,20)])

    def test_incomplete_scan_cannot_be_cleaned(self):
        with self.assertRaises(ValueError):windows({'status':'partial'})

    def test_bad_timestamp_cannot_be_cleaned(self):
        with self.assertRaises(ValueError):windows({'status':'complete','duration_seconds':20,
            'findings':[{'timestamp_s':float('nan')}]})

    def test_gate_returns_cleaned_background_for_complete_flagged_scan(self):
        from content_gate import require_content_screen
        def scan(command,**kwargs):
            result=Path(command[command.index('--result-file')+1])
            clean=command[command.index('--source')+1]=='cleaned.mp4'
            result.write_text(json.dumps({'reports':[{'status':'complete','findings':[] if clean else [{'timestamp_s':3}]}]}))
            return SimpleNamespace(returncode=0 if clean else 2)
        with patch.dict('os.environ',{'CONTENT_FLAG_ACTION':'blur'}),patch('content_gate.screening_slot',return_value=nullcontext()),patch('content_gate.subprocess.run',side_effect=scan),patch('content_blur.create',return_value=Path('cleaned.mp4')):
            self.assertEqual(require_content_screen('source.mp4'),Path('cleaned.mp4'))

    def test_gate_never_blurs_partial_scan(self):
        from content_gate import require_content_screen
        def scan(command,**kwargs):
            Path(command[command.index('--result-file')+1]).write_text(json.dumps({'reports':[{'status':'partial','findings':[{'timestamp_s':3}]}]}))
            return SimpleNamespace(returncode=2)
        with patch.dict('os.environ',{'CONTENT_FLAG_ACTION':'blur'}),patch('content_gate.screening_slot',return_value=nullcontext()),patch('content_gate.subprocess.run',side_effect=scan),patch('content_blur.create') as blur:
            with self.assertRaises(RuntimeError):require_content_screen('source.mp4')
            blur.assert_not_called()

    def test_retry_without_fresh_report_is_rejected_immediately(self):
        from content_gate import require_content_screen
        calls=[]
        def scan(command,**kwargs):
            calls.append(command)
            result=Path(command[command.index('--result-file')+1])
            if len(calls)==1:
                result.write_text(json.dumps({'reports':[{'status':'complete','findings':[{'timestamp_s':3}]}]}))
                return SimpleNamespace(returncode=2)
            # A broken checker reports success but produces no new report.
            return SimpleNamespace(returncode=0)
        with patch.dict('os.environ',{'CONTENT_FLAG_ACTION':'blur'}),patch('content_gate.screening_slot',return_value=nullcontext()),patch('content_gate.subprocess.run',side_effect=scan),patch('content_blur.create',return_value=Path('cleaned.mp4')) as blur:
            with self.assertRaisesRegex(RuntimeError,'Blur verification failed'):
                require_content_screen('source.mp4')
            self.assertEqual(blur.call_count,1)

    def test_persistent_flags_are_bounded_and_blocked(self):
        from content_gate import require_content_screen
        def scan(command,**kwargs):
            Path(command[command.index('--result-file')+1]).write_text(json.dumps({'reports':[{'status':'complete','findings':[{'timestamp_s':3}]}]}))
            return SimpleNamespace(returncode=2)
        with patch.dict('os.environ',{'CONTENT_FLAG_ACTION':'blur'}),patch('content_gate.screening_slot',return_value=nullcontext()),patch('content_gate.subprocess.run',side_effect=scan),patch('content_blur.create',return_value=Path('cleaned.mp4')) as blur:
            with self.assertRaisesRegex(RuntimeError,'two blur passes'):require_content_screen('source.mp4')
            self.assertEqual([c.kwargs['radius'] for c in blur.call_args_list],[40,96])

    def test_stronger_blur_requires_clean_verified_report(self):
        from content_gate import require_content_screen
        responses=iter([(2,3),(2,12),(0,None)])
        def scan(command,**kwargs):
            code,timestamp=next(responses)
            Path(command[command.index('--result-file')+1]).write_text(json.dumps({'reports':[{'status':'complete','source_sha256':'original' if timestamp==3 else 'encoded','duration_seconds':20,'findings':[{'timestamp_s':timestamp}] if code else []}]}))
            return SimpleNamespace(returncode=code)
        with patch.dict('os.environ',{'CONTENT_FLAG_ACTION':'blur'}),patch('content_gate.screening_slot',return_value=nullcontext()),patch('content_gate.subprocess.run',side_effect=scan),patch('content_blur.create',side_effect=[Path('first.mp4'),Path('strong.mp4')]) as blur:
            self.assertEqual(require_content_screen('source.mp4'),Path('strong.mp4'))
            self.assertEqual(blur.call_args_list[1].args[0],Path('source.mp4').resolve())
            retry_report=blur.call_args_list[1].args[1]
            self.assertEqual(retry_report['source_sha256'],'original')
            self.assertEqual(windows(retry_report),[(0,7),(8,16)])
            self.assertEqual(blur.call_args_list[0].args[1]['findings'],[{'timestamp_s':3}])

if __name__=='__main__':unittest.main()
