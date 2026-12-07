"""Deployment contract checks; no Docker daemon or GPU needed."""
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


class DeploymentConfigTests(unittest.TestCase):
    def test_combined_workers_receive_logo_and_visual_policy(self):
        config = yaml.safe_load((ROOT / 'compose.gpu.yml').read_text())
        for name in ('gpu-worker', 'cpu-worker'):
            env = config['services'][name]['environment']
            self.assertEqual(env['KARAOKE_LOGO'],
                             '${KARAOKE_LOGO:-/app/assets/logo-karaoke-cmyk-transparent.png}')
            self.assertEqual(env['CONTENT_FLAG_ACTION'], '${CONTENT_FLAG_ACTION:-blur}')
            for setting in ('KARAOKE_COUNTDOWN_STYLE', 'KARAOKE_COUNTDOWN_COLOUR',
                            'KARAOKE_HIGHLIGHT_COLOUR'):
                self.assertIn(setting, env)

    def test_remote_workers_read_selected_env_file(self):
        config = yaml.safe_load((ROOT / 'compose.worker.yml').read_text())
        for name in ('gpu-worker', 'cpu-worker'):
            self.assertEqual(config['services'][name]['env_file'],
                             ['${CLOUD_ENV_FILE:-.env.gpu}'])

    def test_remote_workers_bound_native_thread_pools(self):
        config = yaml.safe_load((ROOT / 'compose.worker.yml').read_text())
        for name in ('gpu-worker', 'cpu-worker'):
            env = config['services'][name]['environment']
            for setting in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS'):
                self.assertEqual(env[setting], '${CLOUD_THREADS:-2}')


if __name__ == '__main__':
    unittest.main()
