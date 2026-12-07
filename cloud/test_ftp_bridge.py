import ftplib
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import httpx
from unittest.mock import Mock, patch

from cloud.ftp_bridge import convert_one, conversion_recipe, api_request


class ControlRetryTests(unittest.TestCase):
    @patch('cloud.ftp_bridge.time.sleep')
    def test_transient_poll_failure_recovers(self, sleep):
        request = httpx.Request('GET', 'https://example.test/status')
        client = Mock()
        client.get.side_effect = [httpx.ReadTimeout('timeout'),
            httpx.Response(503, request=request),
            httpx.Response(200, request=request, json={'status': 'completed'})]
        self.assertEqual(api_request(client, 'get', '/status').json()['status'], 'completed')
        self.assertEqual(client.get.call_count, 3)

    @patch('cloud.ftp_bridge.time.sleep')
    def test_auth_failure_is_not_retried(self, sleep):
        client = Mock()
        client.post.return_value = httpx.Response(401, request=httpx.Request('POST', 'https://example.test/jobs'))
        with self.assertRaises(httpx.HTTPStatusError):
            api_request(client, 'post', '/jobs', json={'source': 'same'})
        client.post.assert_called_once()
        sleep.assert_not_called()

    @patch('cloud.ftp_bridge.time.sleep')
    def test_lost_submission_response_retries_same_request_with_bound(self, sleep):
        client = Mock()
        client.post.side_effect = httpx.ReadTimeout('lost response')
        with self.assertRaises(httpx.ReadTimeout):
            api_request(client, 'post', '/jobs', json={'source': 'same'})
        self.assertEqual(client.post.call_count, 4)
        self.assertTrue(all(call.kwargs == {'json': {'source': 'same'}} for call in client.post.call_args_list))
        self.assertEqual(sleep.call_count, 3)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = {'tenant_id': 'test'}
        self.source = '/Danish/Artist - Song.mp3'
        self.remote = Mock()
        self.remote.json.side_effect = ftplib.error_perm('550 Missing')
        self.remote.facts.return_value = {'size': '5'}
        self.remote.digest.return_value = hashlib.sha256(b'audio').hexdigest()
        # Match the real transport's required signature, not a permissive Mock.
        def download(source, local, size):
            self.assertEqual(size, 5)
            local.write_bytes(b'audio')
        self.remote.download = download
        self.store = Mock()
        self.store.download.side_effect = lambda key, path, checksum: path.write_bytes(b'video')
        self.client = Mock()
        self.client.__enter__ = Mock(return_value=self.client)
        self.client.__exit__ = Mock(return_value=False)
        self.client.post.return_value.json.return_value = {'job_id': '1234567890'}
        self.client.get.return_value.json.return_value = {
            'status': 'completed', 'stage': 'cpu', 'result': {'assets': {
                'video': {'key': 'output', 'sha256': hashlib.sha256(b'video').hexdigest()}}}}
        settings = SimpleNamespace(scratch=self.temp.name, admin_secret='test')
        for target, value in [('Settings.load', Mock(return_value=settings)),
                              ('Storage', Mock(return_value=self.store)),
                              ('Remote', Mock(return_value=self.remote)),
                              ('httpx.Client', Mock(return_value=self.client))]:
            p = patch('cloud.ftp_bridge.' + target, value)
            p.start(); self.addCleanup(p.stop)
        p = patch.dict('os.environ', {'CLOUD_API_URL': 'https://example.test'})
        p.start(); self.addCleanup(p.stop)

    def test_download_publish_receipt_and_cleanup(self):
        uploads = []
        def upload(local, remote):
            uploads.append((remote, local.read_bytes()))
        self.remote.upload.side_effect = upload
        convert_one(self.config, self.source)
        self.assertEqual(uploads[0][1], b'video')
        receipt = json.loads(uploads[1][1])
        self.assertEqual(receipt['output'], uploads[0][0])
        self.assertEqual(receipt['recipe'], conversion_recipe(self.config, self.source))
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])

    def test_failed_video_upload_never_writes_completion_receipt(self):
        self.remote.upload.side_effect = ValueError('Uploaded checksum mismatch')
        with self.assertRaises(ValueError): convert_one(self.config, self.source)
        self.assertEqual(self.remote.upload.call_count, 1)
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])

    def test_source_checksum_mismatch_never_submits_job(self):
        self.remote.digest.return_value = 'changed'
        with self.assertRaises(ValueError): convert_one(self.config, self.source)
        self.client.post.assert_not_called()

    def test_matching_receipt_skips_but_changed_recipe_submits(self):
        self.remote.json.side_effect = None
        checksum = self.remote.digest.return_value
        self.remote.json.return_value = {'source': self.source, 'source_sha256': checksum,
            'output': '/Danish/karaoke/old.mp4', 'sha256': checksum,
            'recipe': conversion_recipe(self.config, self.source)}
        convert_one(self.config, self.source)
        self.client.post.assert_not_called()
        convert_one(dict(self.config, model='htdemucs_ft'), self.source)
        self.client.post.assert_called_once()

    def test_revision_change_reaches_api_instead_of_skipping_old_output(self):
        self.remote.json.side_effect = None
        checksum = self.remote.digest.return_value
        self.remote.json.return_value = {'source': self.source, 'source_sha256': checksum,
            'output': '/Danish/karaoke/old.mp4', 'sha256': checksum,
            'recipe': conversion_recipe(self.config, self.source)}
        convert_one(dict(self.config, recipe_revision='jan-logo-2'), self.source)
        submitted = self.client.post.call_args.kwargs['json']
        self.assertEqual(submitted['recipe_revision'], 'jan-logo-2')
        from cloud.api import Submission
        self.assertEqual(Submission(**submitted).model_dump()['recipe_revision'], 'jan-logo-2')


if __name__ == '__main__': unittest.main()
