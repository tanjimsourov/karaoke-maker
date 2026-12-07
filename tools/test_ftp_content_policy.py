import os
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ftp_cloud_batch import content_action, convert, recipe_sha


class ContentPolicyTests(unittest.TestCase):
    def test_default_logo_content_changes_recipe(self):
        with tempfile.TemporaryDirectory() as temp,patch('ftp_cloud_batch.ROOT',Path(temp)), \
             patch.dict(os.environ, {'KARAOKE_LOGO':''}):
            assets=Path(temp)/'assets';assets.mkdir()
            logo=assets/'logo.png';logo.write_bytes(b'first')
            before=recipe_sha({})
            logo.write_bytes(b'second')
            self.assertNotEqual(before,recipe_sha({}))

    def test_explicit_batch_policy_wins_over_host(self):
        with patch.dict(os.environ, {'CONTENT_FLAG_ACTION':'block'}):
            self.assertEqual(content_action({'content_flag_action':'blur'}),'blur')

    def test_environment_compatibility(self):
        with patch.dict(os.environ, {'CONTENT_FLAG_ACTION':'blur'}):
            self.assertEqual(content_action({}),'blur')

    def test_unknown_policy_rejected(self):
        with self.assertRaises(ValueError):
            content_action({'content_flag_action':'skip'})

    def test_conversion_child_receives_batch_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'Artist - Title.mp4'
            source.write_bytes(b'input')
            def run(command, **kwargs):
                self.assertEqual(kwargs['env']['CONTENT_FLAG_ACTION'],'blur')
                job=json.loads((source.parent/'job.json').read_text())
                self.assertEqual(job['render']['countdown_style'],'circle')
                self.assertEqual(job['render']['countdown_colour'],'#123456')
                output=source.parent/'exports'
                output.mkdir()
                (output/'Title.mp4').write_bytes(b'video')
            with patch.dict(os.environ, {'CONTENT_FLAG_ACTION':'block','KARAOKE_COUNTDOWN_STYLE':'circle','KARAOKE_COUNTDOWN_COLOUR':'#123456'}), \
                 patch('render_encoder.resolve_encoder',return_value='libx264'), \
                 patch('ftp_cloud_batch.subprocess.run',side_effect=run), \
                 patch('server_batch.verify_existing'):
                self.assertEqual(convert(source,{'content_flag_action':'blur'}).name,'Title.mp4')


if __name__=='__main__':unittest.main()
