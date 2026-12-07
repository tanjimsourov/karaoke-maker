import os
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from sqlalchemy.engine import make_url
from cloud.settings import Settings, broker_url


class ConnectionSettingsTests(unittest.TestCase):
    def environment(self):
        return {'CLOUD_JWT_SECRET': 'j' * 40, 'CLOUD_ADMIN_SECRET': 'a' * 40,
                'CLOUD_BUCKET': 'test-bucket',
                'POSTGRES_PASSWORD': 'p@ss:/#%? space+æ',
                'REDIS_PASSWORD': 'r@ss:/#%? space+ø'}

    def test_raw_passwords_survive_url_encoding(self):
        env = self.environment()
        with patch.dict(os.environ, env, clear=True):
            settings = Settings.load()
            self.assertEqual(make_url(settings.database).password, env['POSTGRES_PASSWORD'])
            redis = urlsplit(settings.broker)
            self.assertEqual(unquote(redis.password), env['REDIS_PASSWORD'])
            self.assertEqual(redis.hostname, 'redis')
            self.assertEqual(redis.path, '/0')
            self.assertEqual(settings.broker, broker_url())

    def test_external_connection_urls_are_preserved(self):
        env = self.environment()
        env.update(CLOUD_DATABASE_URL='postgresql+psycopg://user:p%40ss@db.example/db?sslmode=require',
                   CLOUD_BROKER_URL='rediss://:p%40ss@queue.example:6380/2?ssl_cert_reqs=required')
        with patch.dict(os.environ, env, clear=True):
            settings = Settings.load()
            self.assertEqual(settings.database, env['CLOUD_DATABASE_URL'])
            self.assertEqual(settings.broker, env['CLOUD_BROKER_URL'])
            self.assertEqual(broker_url(), settings.broker)

    def test_empty_external_values_use_compose_passwords(self):
        env = self.environment()
        env.update(CLOUD_DATABASE_URL='', CLOUD_BROKER_URL='')
        with patch.dict(os.environ, env, clear=True):
            settings = Settings.load()
            self.assertEqual(make_url(settings.database).host, 'database')
            self.assertEqual(unquote(urlsplit(settings.broker).password), env['REDIS_PASSWORD'])
