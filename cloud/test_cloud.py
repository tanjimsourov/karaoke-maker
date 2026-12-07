import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient
from cloud.api import create_app
from cloud.database import Base, Endpoint, Job, Track, Event, connect, utcnow
from cloud.security import hash_secret, verify_secret
from cloud.settings import Settings
from cloud.jobs import claim, transition, recoverable, fail, renew
from cloud.engine import cleanup, cues, restore
from cloud.storage import key, sha256, Storage


class FakeStore:
    def signed(self, name, seconds=900):
        return 'https://example.test/' + name + '?signed=yes'


class AllowLogin:
    def allow(self, address):return True


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.settings = Settings('sqlite:///'+str(self.root/'db.sqlite'), 'redis://unused', 'j'*40, 'a'*40,
                                 'bucket', None, 'eu-central-1', str(self.root/'scratch'))
        engine, self.Session = connect(self.settings.database)
        Base.metadata.create_all(engine)
        with self.Session.begin() as s:
            for tenant in ('one','two'):
                s.add(Endpoint(tenant=tenant, endpoint='device', secret_hash=hash_secret('password'*5), enabled=True))
        self.client = TestClient(create_app(self.settings, FakeStore(),limiter=AllowLogin()))
        self.auth = self.login('one')

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def login(self, tenant):
        r = self.client.post('/v1/auth/token', json={'tenant_id':tenant,'endpoint_id':'device','api_secret':'password'*5})
        self.assertEqual(r.status_code,200,r.text)
        return {'Authorization':'Bearer '+r.json()['access_token']}

    def request(self, **changes):
        return dict(tenant_id='one', source_key='sources/one/song.mp4', source_sha256='f'*64,
                    title='Song', artist='Artist', **changes)

    def submit(self):
        return self.client.post('/v1/jobs',json=self.request(),headers={'X-Admin-Key':'a'*40})

    def test_auth_checks_secret_and_revocation(self):
        bad=self.client.post('/v1/auth/token',json={'tenant_id':'one','endpoint_id':'device','api_secret':'bad-password-long-enough'})
        self.assertEqual(bad.status_code,401)
        with self.Session.begin() as s:s.get(Endpoint,('one','device')).enabled=False
        self.assertEqual(self.client.get('/v1/catalog/tracks',headers=self.auth).status_code,403)

    def test_cleanup_metrics_require_admin_and_report_backlog(self):
        from cloud.database import PendingCleanup
        self.assertEqual(self.client.get('/metrics', headers=self.auth).status_code, 403)
        with self.Session.begin() as session:
            session.add(PendingCleanup(job_id='one', object_key='checkpoints/private-one', attempts=0))
            session.add(PendingCleanup(job_id='two', object_key='checkpoints/private-two', attempts=2))
        response = self.client.get('/metrics', headers={'X-Admin-Key': 'a'*40})
        self.assertEqual(response.status_code, 200)
        self.assertIn('karaoke_cleanup_pending 2\n', response.text)
        self.assertIn('karaoke_cleanup_retrying 1\n', response.text)
        self.assertNotIn('private-one', response.text)

    def test_admin_submission_idempotent_and_tenant_isolated(self):
        self.assertEqual(self.client.post('/v1/jobs',json=self.request()).status_code,403)
        first=self.submit();self.assertEqual(first.status_code,202,first.text)
        self.assertEqual(first.json()['job_id'],self.submit().json()['job_id'])
        other=self.login('two')
        self.assertEqual(self.client.get('/v1/jobs/'+first.json()['job_id'],headers=other).status_code,404)

    def test_reject_source_outside_tenant_and_unpaired_lyrics(self):
        data=self.request();data['source_key']='sources/two/private.mp4'
        self.assertEqual(self.client.post('/v1/jobs',json=data,headers={'X-Admin-Key':'a'*40}).status_code,422)
        data=self.request(lyrics_key='sources/one/words.txt')
        self.assertEqual(self.client.post('/v1/jobs',json=data,headers={'X-Admin-Key':'a'*40}).status_code,422)

    def test_job_leases_resume_and_atomic_publication(self):
        job=self.submit().json()['job_id']
        token=claim(self.Session,job,'gpu');self.assertTrue(token)
        self.assertIsNone(claim(self.Session,job,'gpu'))
        self.assertTrue(renew(self.Session,job,token))
        with self.assertRaises(RuntimeError):transition(self.Session,job,'wrong',checkpoint={})
        transition(self.Session,job,token,checkpoint={'key':'checkpoint','sha256':'f'*64})
        self.assertIn((job,'cpu'),recoverable(self.Session))
        token=claim(self.Session,job,'cpu')
        manifest={'language':'en','assets':{'instrumental':{'key':'published/one/a.m4a'}},'metrics':{}}
        transition(self.Session,job,token,manifest=manifest)
        # A late cleanup error or broker redelivery must not requeue a published song.
        fail(self.Session,job,token,'checkpoint cleanup failed')
        self.assertIsNone(claim(self.Session,job,'cpu'))
        with self.Session() as s:
            self.assertEqual(s.get(Job,job).status,'completed')
            self.assertIsNone(s.get(Job,job).checkpoint)
        self.assertNotIn((job,'cpu'),recoverable(self.Session))
        response=self.client.get('/v1/tracks/'+job+'/manifest',headers=self.auth)
        self.assertEqual(response.status_code,200,response.text)
        self.assertIn('signed=yes',response.json()['assets']['instrumental']['url'])
        self.assertEqual(self.client.get('/v1/tracks/'+job+'/manifest',headers=self.login('two')).status_code,404)

    def test_retry_is_bounded(self):
        job=self.submit().json()['job_id']
        for i in range(3):
            token=claim(self.Session,job,'gpu');self.assertTrue(token)
            fail(self.Session,job,token,'error')
        self.assertIsNone(claim(self.Session,job,'gpu'))
        with self.Session() as s:self.assertEqual(s.get(Job,job).status,'failed')

    def test_broker_failure_after_checkpoint_keeps_cpu_resume(self):
        from cloud.tasks import process
        job = self.submit().json()['job_id']
        asset = {'key': 'checkpoints/test.tar', 'sha256': 'f'*64}
        with patch('cloud.tasks.Settings.load', return_value=self.settings), \
             patch('cloud.tasks.Storage'), patch('cloud.engine.infer'), \
             patch('cloud.engine.checkpoint', return_value=asset), \
             patch('cloud.tasks.enqueue', side_effect=ConnectionError('broker offline')):
            with self.assertRaises(ConnectionError):
                process(job, 'gpu')
        with self.Session() as session:
            row = session.get(Job, job)
            self.assertEqual((row.stage, row.status, row.attempts), ('cpu', 'queued', 0))
            self.assertEqual(row.checkpoint, asset)
        self.assertIn((job, 'cpu'), recoverable(self.Session))

    def test_dispatch_cleans_published_checkpoint_before_broker_failure(self):
        from cloud.database import PendingCleanup
        from cloud.tasks import dispatch
        job = self.submit().json()['job_id']
        with self.Session.begin() as session:
            session.add(PendingCleanup(job_id='published', object_key='checkpoints/published.tar'))
        store = MagicMock()
        with patch('cloud.tasks.Settings.load', return_value=self.settings), \
             patch('cloud.tasks.Storage', return_value=store), \
             patch('cloud.tasks.enqueue', side_effect=ConnectionError('broker offline')):
            with self.assertRaises(ConnectionError):
                dispatch()
        store.client.delete_object.assert_called_once_with(
            Bucket=store.bucket, Key='checkpoints/published.tar')
        with self.Session() as session:
            self.assertIsNone(session.get(PendingCleanup, 'published'))
            self.assertEqual(session.get(Job, job).status, 'queued')

    def test_cleanup_failure_after_publication_keeps_completed_video(self):
        from cloud.tasks import process
        job = self.submit().json()['job_id']
        token = claim(self.Session, job, 'gpu')
        transition(self.Session, job, token, checkpoint={'key': 'checkpoint', 'sha256': 'f'*64})
        store = MagicMock()
        store.client.delete_object.side_effect = ConnectionError('storage offline')
        manifest = {'language': 'en', 'assets': {'video': {'key': 'published/one/video.mp4'}}, 'metrics': {}}
        with patch('cloud.tasks.Settings.load', return_value=self.settings), \
             patch('cloud.tasks.Storage', return_value=store), patch('cloud.engine.restore'), \
             patch('cloud.engine.publish', return_value=manifest):
            process(job, 'cpu')
        with self.Session() as session:
            self.assertEqual(session.get(Job, job).status, 'completed')
            self.assertEqual(session.get(Track, job).manifest['assets'], manifest['assets'])
        self.assertNotIn((job, 'cpu'), recoverable(self.Session))

        from cloud.database import PendingCleanup
        from cloud.tasks import cleanup_checkpoints
        with self.Session() as session:
            self.assertEqual(session.get(PendingCleanup, job).object_key, 'checkpoint')
            self.assertEqual(session.get(PendingCleanup, job).attempts, 1)
        store.client.delete_object.side_effect = None
        calls = store.client.delete_object.call_count
        cleanup_checkpoints(self.Session, store)
        self.assertEqual(store.client.delete_object.call_count, calls)
        with self.Session.begin() as session:
            session.get(PendingCleanup, job).next_attempt = utcnow() - dt.timedelta(seconds=1)
        cleanup_checkpoints(self.Session, store)
        with self.Session() as session:
            self.assertIsNone(session.get(PendingCleanup, job))
            self.assertEqual(session.get(Job, job).status, 'completed')
        calls = store.client.delete_object.call_count
        cleanup_checkpoints(self.Session, store)
        self.assertEqual(store.client.delete_object.call_count, calls)

    def test_expired_worker_is_recovered(self):
        job=self.submit().json()['job_id'];claim(self.Session,job,'gpu')
        with self.Session.begin() as s:s.get(Job,job).lease_until=utcnow()-dt.timedelta(seconds=1)
        self.assertIn((job,'gpu'),recoverable(self.Session))

    def test_expired_lease_cannot_renew_or_publish(self):
        job=self.submit().json()['job_id']
        token=claim(self.Session,job,'gpu')
        with self.Session.begin() as s:
            s.get(Job,job).lease_until=utcnow()-dt.timedelta(seconds=1)
        self.assertFalse(renew(self.Session,job,token))
        with self.assertRaises(RuntimeError):
            transition(self.Session,job,token,checkpoint={'key':'stale'})
        replacement=claim(self.Session,job,'gpu')
        self.assertTrue(replacement)
        self.assertNotEqual(token,replacement)
        fail(self.Session,job,token,'late failure')
        with self.Session() as s:
            self.assertEqual(s.get(Job,job).lease_token,replacement)

    def test_telemetry_idempotency_and_endpoint_binding(self):
        body={'event_id':'a','endpoint_id':'device','event_type':'heartbeat','timestamp':utcnow().isoformat()}
        for _ in range(2):self.assertEqual(self.client.post('/v1/telemetry/heartbeat',json=body,headers=self.auth).status_code,202)
        with self.Session() as s:self.assertEqual(len(s.query(Event).all()),1)
        body['endpoint_id']='someone-else'
        self.assertEqual(self.client.post('/v1/telemetry/heartbeat',json=body,headers=self.auth).status_code,403)

    def test_cleanup_and_keys_reject_escape(self):
        scratch=self.root/'scratch';root=scratch/'abc123';root.mkdir(parents=True);(root/'temp').write_text('x')
        cleanup(root,scratch);self.assertFalse(root.exists())
        with self.assertRaises(ValueError):cleanup(self.root,scratch)
        for name in ('../secret','/absolute','sources/a/../secret','a\\b'):
            with self.assertRaises(ValueError):key(name)

    def test_cues_keep_source_sweep_and_intro_offset(self):
        result=cues([{'text':'Hello','words':[{'word':'Hello','start':1,'end':2,'sweep':[[1,0],[1.9,.1],[2,1]]}]}])
        self.assertEqual(result[0]['words'][0]['start_ms'],11000)
        self.assertEqual(result[0]['words'][0]['sweep'][1],[11900,.1])
        with self.assertRaises(ValueError):cues([{'text':'Missing timing','words':[]}])

    def test_secret_hash_is_salted(self):
        a,b=hash_secret('secret'),hash_secret('secret')
        self.assertNotEqual(a,b);self.assertTrue(verify_secret('secret',a));self.assertFalse(verify_secret('wrong',a))


if __name__=='__main__':unittest.main()
