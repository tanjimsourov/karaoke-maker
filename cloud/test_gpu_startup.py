"""Exercise the real launcher with stand-in host commands; no rental required."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SHELL = (r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt'
         else shutil.which('sh'))


@unittest.skipUnless(SHELL and Path(SHELL).is_file(), 'POSIX shell unavailable')
class GPUStartupTests(unittest.TestCase):
    def launch(self, *, configured=True, failure=''):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'tools').mkdir()
            script = root / 'tools/start_gpu.sh'
            script.write_text((ROOT / 'tools/start_gpu.sh').read_text(), newline='\n')
            if configured:
                (root / 'selected.env').write_text('')
            for name in ('docker', 'nvidia-smi'):
                command = root / name
                command.write_text(
                    '#!/bin/sh\n'
                    f'echo "{name} $*" >> calls.txt\n'
                    f'[ "$FAIL_COMMAND" != "{name}" ] || exit 9\n', newline='\n')
                command.chmod(0o755)
            env = dict(os.environ, CLOUD_ENV_FILE='selected.env', FAIL_COMMAND=failure)
            result = subprocess.run(
                [SHELL, '-c', 'export PATH="$PWD:$PATH"; sh tools/start_gpu.sh'],
                cwd=root, env=env, capture_output=True, text=True)
            calls = (root / 'calls.txt').read_text() if (root / 'calls.txt').exists() else ''
            return result, calls

    def test_selected_configuration_reaches_validation_and_start(self):
        result, calls = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--env-file selected.env -f compose.gpu.yml config --quiet', calls)
        self.assertIn('--env-file selected.env -f compose.gpu.yml up --build -d', calls)
        self.assertIn('preflight', result.stdout)

    def test_missing_configuration_does_not_start_services(self):
        result, calls = self.launch(configured=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Configuration missing', result.stderr)
        self.assertEqual(calls, '')

    def test_failed_gpu_check_does_not_start_services(self):
        result, calls = self.launch(failure='nvidia-smi')
        self.assertEqual(result.returncode, 9)
        self.assertNotIn('up --build', calls)


if __name__ == '__main__':
    unittest.main()
