import os
import unittest
from unittest.mock import patch
from cloud.settings import env_bool
from cloud.ftp_bridge import config_from_env
from cloud.engine import render_settings

class EnvTests(unittest.TestCase):
    def test_render_defaults_and_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(render_settings('libx264')['countdown_style'], 'arc')
        with patch.dict(os.environ, {'KARAOKE_COUNTDOWN_STYLE':'circle',
                'KARAOKE_COUNTDOWN_COLOUR':'#123456', 'KARAOKE_HIGHLIGHT_COLOUR':'#ABCDEF'}, clear=True):
            settings = render_settings('h264_nvenc')
            self.assertEqual(settings['countdown_style'], 'circle')
            self.assertEqual(settings['countdown_colour'], '#123456')
            self.assertEqual(settings['highlight_colour'], '#ABCDEF')
            self.assertEqual(settings['encoder'], 'h264_nvenc')

    def test_invalid_render_configuration(self):
        for values in ({'KARAOKE_COUNTDOWN_STYLE':'wrong'}, {'KARAOKE_COUNTDOWN_COLOUR':'red'}):
            with patch.dict(os.environ, values, clear=True):
                with self.assertRaises(ValueError): render_settings('libx264')

    def config(self, **extra):
        values = dict(KARAOKE_FTP_HOST='example.test', KARAOKE_FTP_USER='user',
                      KARAOKE_FTP_PASSWORD='secret', CLOUD_FTP_TENANT='pilot', CLOUD_FTP_FOLDER='/Danish/MP3')
        values.update(extra)
        with patch.dict(os.environ, values, clear=True): return config_from_env()

    def test_defaults(self):
        c = self.config()
        self.assertEqual(c['model'], 'htdemucs')
        self.assertNotIn('source_type', c)
        self.assertNotIn('password', c)
        self.assertTrue(c['tls'])

    def test_karaoke_source(self):
        self.assertEqual(self.config(CLOUD_FTP_SOURCE_TYPE='zoom')['source_type'], 'zoom')

    def test_invalid(self):
        for option in [dict(CLOUD_FTP_FOLDER='/../bad'), dict(CLOUD_FTP_WORKERS='0'),
                       dict(CLOUD_FTP_MODEL='wrong'), dict(CLOUD_FTP_EXTENSIONS='.exe'),
                       dict(KARAOKE_FTP_TLS='maybe')]:
            with self.assertRaises(ValueError): self.config(**option)

    def test_player_flag(self):
        with patch.dict(os.environ, {'CLOUD_PLAYER_ENABLED':'false'}):
            self.assertFalse(env_bool('CLOUD_PLAYER_ENABLED', True))
