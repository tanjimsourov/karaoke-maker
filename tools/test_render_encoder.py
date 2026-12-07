import unittest
from unittest.mock import patch
from types import SimpleNamespace
from render_encoder import resolve_encoder

class EncoderTests(unittest.TestCase):
    def setUp(self):resolve_encoder.cache_clear()
    def test_auto_uses_successful_encode(self):
        with patch('render_encoder.subprocess.run',return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(resolve_encoder('auto','ffmpeg'),'h264_nvenc')
            self.assertEqual(resolve_encoder('auto','ffmpeg'),'h264_nvenc')
            self.assertEqual(run.call_count,1)
    def test_auto_falls_back_after_failed_encode(self):
        with patch('render_encoder.subprocess.run',return_value=SimpleNamespace(returncode=1)):
            self.assertEqual(resolve_encoder('auto','ffmpeg'),'libx264')
    def test_failed_probe_explains_cpu_fallback(self):
        with patch('render_encoder.subprocess.run', return_value=SimpleNamespace(
                returncode=1, stderr=b'OpenEncodeSessionEx failed: unsupported device')), \
                patch('builtins.print') as output:
            self.assertEqual(resolve_encoder('auto', 'ffmpeg'), 'libx264')
            self.assertTrue(any('unsupported device' in str(call) for call in output.call_args_list))
    def test_explicit_selection_is_preserved(self):
        with patch('render_encoder.subprocess.run') as run:
            self.assertEqual(resolve_encoder('h264_nvenc','ffmpeg'),'h264_nvenc')
            run.assert_not_called()
    def test_unknown_encoder_rejected(self):
        with self.assertRaises(ValueError):resolve_encoder('wrong','ffmpeg')

if __name__=='__main__':unittest.main()
